import hashlib
import hmac
import os
import re
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText

from database.connection import get_db
from database.models import _get_next_id

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# ── OTP-based password reset config ──────────────────────────────────────────
OTP_TTL_MINUTES = int(os.getenv("OTP_TTL_MINUTES", "5"))
OTP_MAX_ATTEMPTS = int(os.getenv("OTP_MAX_ATTEMPTS", "5"))
OTP_RESEND_COOLDOWN_SECONDS = int(os.getenv("OTP_RESEND_COOLDOWN_SECONDS", "60"))
OTP_MAX_REQUESTS_PER_HOUR = int(os.getenv("OTP_MAX_REQUESTS_PER_HOUR", "5"))
RESET_SESSION_TTL_MINUTES = int(os.getenv("OTP_RESET_SESSION_TTL_MINUTES", "10"))
# Keyed with the app's existing JWT secret: a 6-digit OTP only has ~20 bits of
# entropy, so a leaked DB of *unkeyed* hashes (unlike the old 256-bit reset
# token, which was fine as plain SHA-256) would be brute-forceable in well
# under a second. HMAC closes that off without a new secret to manage.
_OTP_HMAC_KEY = os.getenv("JWT_SECRET", "").encode("utf-8")


def _now():
    return datetime.now(timezone.utc)


# ── Password hashing (PBKDF2-HMAC-SHA256, stdlib only) ──────────────────────

def _hash_password(password: str, salt: bytes = None) -> tuple[str, str]:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return digest.hex(), salt.hex()


def _verify_password(password: str, password_hash: str, salt_hex: str) -> bool:
    digest, _ = _hash_password(password, bytes.fromhex(salt_hex))
    return secrets.compare_digest(digest, password_hash)


# ── Signup / login ───────────────────────────────────────────────────────────

def create_user(name: str, email: str, password: str) -> dict:
    """Creates a new user account. Raises ValueError on invalid input or if
    the email is already registered."""
    name = (name or "").strip()
    email = (email or "").strip().lower()

    if not name:
        raise ValueError("Name is required.")
    if not EMAIL_RE.match(email):
        raise ValueError("Enter a valid email address.")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")

    db = get_db()
    if db.users.find_one({"email": email}):
        raise ValueError("An account with this email already exists.")

    password_hash, salt = _hash_password(password)
    user_id = _get_next_id("users")
    db.users.insert_one({
        "id": user_id,
        "name": name,
        "email": email,
        "password_hash": password_hash,
        "salt": salt,
        "created_at": _now(),
    })
    return {"id": user_id, "name": name, "email": email}


def verify_password(user_id: int, password: str) -> bool:
    """Re-verifies the current password for an already-authenticated user
    (looked up by id, not email) - used by the delete-account flow, where
    the caller is identified by their session/JWT rather than a login
    form. Returns False (not an exception) for an unknown user_id so
    callers can treat "user vanished" and "wrong password" identically."""
    db = get_db()
    user = db.users.find_one({"id": user_id})
    if not user:
        return False
    return _verify_password(password, user["password_hash"], user["salt"])


def authenticate(email: str, password: str) -> dict | None:
    """Returns {"id", "name", "email"} on success, None on bad credentials."""
    email = (email or "").strip().lower()
    db = get_db()
    user = db.users.find_one({"email": email})
    if not user:
        return None
    if not _verify_password(password, user["password_hash"], user["salt"]):
        return None
    return {"id": user["id"], "name": user["name"], "email": user["email"]}


# ── Forgot / reset password (OTP-based) ──────────────────────────────────────

def _hash_otp(otp: str) -> str:
    return hmac.new(_OTP_HMAC_KEY, otp.encode("utf-8"), hashlib.sha256).hexdigest()


def _as_aware(dt: datetime) -> datetime:
    """Mongo round-trips datetimes as tz-naive UTC; normalize before comparing
    against _now() (tz-aware), same fix the old reset-token code applied."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def request_password_reset_otp(email: str) -> tuple[int, str, str] | None:
    """Generates and stores a 6-digit OTP for the given email, invalidating
    any prior active OTP for it, and returns (user_id, name, otp) for the
    caller to email out. Returns None if no account matches the email, OR if
    the request should be silently rate-limited (cooldown between sends /
    too many requests in the last hour) — both cases are handled identically
    by the caller (same generic response, no email sent), so this can't be
    used to probe which emails are registered or to detect rate-limiting."""
    email = (email or "").strip().lower()
    db = get_db()
    user = db.users.find_one({"email": email})
    if not user:
        return None

    now = _now()
    window_start = now - timedelta(hours=1)
    recent_count = db.password_reset_otps.count_documents(
        {"email": email, "created_at": {"$gte": window_start}}
    )
    if recent_count >= OTP_MAX_REQUESTS_PER_HOUR:
        return None

    last = db.password_reset_otps.find_one({"email": email}, sort=[("created_at", -1)])
    if last is not None:
        last_created = _as_aware(last["created_at"])
        if (now - last_created).total_seconds() < OTP_RESEND_COOLDOWN_SECONDS:
            return None

    # A fresh request invalidates any OTP still active for this email — only
    # the newest one is ever valid.
    db.password_reset_otps.update_many(
        {"email": email, "used": False, "invalidated": False},
        {"$set": {"invalidated": True}},
    )

    otp = f"{secrets.randbelow(1_000_000):06d}"
    db.password_reset_otps.insert_one({
        "user_id": user["id"],
        "email": email,
        "otp_hash": _hash_otp(otp),
        "created_at": now,
        "expires_at": now + timedelta(minutes=OTP_TTL_MINUTES),
        "attempt_count": 0,
        "verified": False,
        "used": False,
        "invalidated": False,
        "reset_session_token_hash": None,
        "reset_session_expires_at": None,
    })
    return user["id"], user["name"], otp


def verify_password_reset_otp(email: str, submitted_otp: str) -> dict:
    """Checks submitted_otp against the newest active OTP for email. Returns
    {"status": "invalid" | "expired" | "too_many_attempts"} on failure, or
    {"status": "success", "reset_session_token": <raw token>} on success —
    the raw token is generated here and only its hash is ever stored; it's
    the only thing the subsequent reset-password call trusts to identify the
    user, so the request body for that call never needs (and must not be
    trusted for) an email/user_id supplied by the frontend."""
    email = (email or "").strip().lower()
    db = get_db()
    # Looked up regardless of invalidated status (only excluding used ones):
    # if the newest record for this email is already dead specifically
    # because it hit the attempt cap, later verify calls against it should
    # keep saying so — not fall back to a generic "Invalid OTP." that reads
    # as "try again," when trying again can never work without a new OTP.
    record = db.password_reset_otps.find_one(
        {"email": email, "used": False},
        sort=[("created_at", -1)],
    )
    if record is None:
        return {"status": "invalid"}

    if record["invalidated"]:
        if record["attempt_count"] >= OTP_MAX_ATTEMPTS:
            return {"status": "too_many_attempts"}
        return {"status": "invalid"}

    now = _now()
    if now > _as_aware(record["expires_at"]):
        db.password_reset_otps.update_one({"_id": record["_id"]}, {"$set": {"invalidated": True}})
        return {"status": "expired"}

    if record["attempt_count"] >= OTP_MAX_ATTEMPTS:
        db.password_reset_otps.update_one({"_id": record["_id"]}, {"$set": {"invalidated": True}})
        return {"status": "too_many_attempts"}

    if not secrets.compare_digest(_hash_otp(submitted_otp or ""), record["otp_hash"]):
        new_count = record["attempt_count"] + 1
        update = {"attempt_count": new_count}
        if new_count >= OTP_MAX_ATTEMPTS:
            update["invalidated"] = True
        db.password_reset_otps.update_one({"_id": record["_id"]}, {"$set": update})
        return {"status": "too_many_attempts" if new_count >= OTP_MAX_ATTEMPTS else "invalid"}

    reset_session_token = secrets.token_urlsafe(32)
    db.password_reset_otps.update_one(
        {"_id": record["_id"]},
        {"$set": {
            "verified": True,
            "reset_session_token_hash": hashlib.sha256(reset_session_token.encode("utf-8")).hexdigest(),
            "reset_session_expires_at": now + timedelta(minutes=RESET_SESSION_TTL_MINUTES),
        }},
    )
    return {"status": "success", "reset_session_token": reset_session_token}


def reset_password_with_session_token(reset_session_token: str, new_password: str) -> tuple[bool, str | None]:
    """Consumes a reset-session token (issued only by a successful
    verify_password_reset_otp call) and sets the new password. The token is
    the sole identifier trusted here — there is no email/user_id in this
    call's input at all, so a forged/guessed identifier can never redirect
    the reset to a different account."""
    if not reset_session_token:
        return False, "Invalid or expired reset session. Please start over."
    if len(new_password) < 8:
        return False, "Password must be at least 8 characters long."

    token_hash = hashlib.sha256(reset_session_token.encode("utf-8")).hexdigest()
    db = get_db()
    record = db.password_reset_otps.find_one({
        "reset_session_token_hash": token_hash,
        "verified": True,
        "used": False,
        "invalidated": False,
    })
    if record is None:
        return False, "Invalid or expired reset session. Please start over."

    if _now() > _as_aware(record["reset_session_expires_at"]):
        db.password_reset_otps.update_one({"_id": record["_id"]}, {"$set": {"invalidated": True}})
        return False, "Reset session expired. Please start over."

    password_hash, salt = _hash_password(new_password)
    db.users.update_one(
        {"id": record["user_id"]},
        {"$set": {"password_hash": password_hash, "salt": salt}},
    )
    db.password_reset_otps.update_one(
        {"_id": record["_id"]},
        {"$set": {"used": True, "invalidated": True}},
    )
    return True, None


def send_otp_email(to_email: str, otp: str) -> tuple[bool, str]:
    """Emails the OTP via SMTP. Returns (sent, message) - message is a
    user-facing status string. If SMTP isn't configured, the OTP is printed
    to the server console instead so local/dev use still works."""
    smtp_user = os.getenv("SMTP_USERNAME", "").strip()
    smtp_password = os.getenv("SMTP_PASSWORD", "").strip()
    if not smtp_user or not smtp_password:
        print(f"[password reset] SMTP not configured. OTP for {to_email}: {otp}")
        return False, "Email isn't configured on this server. Ask the admin to check the server console for your code."

    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    from_email = os.getenv("SMTP_FROM_EMAIL", smtp_user).strip()

    body = (
        f"Hi,\n\nA password reset was requested for your LQ-LegalAI account.\n"
        f"Your one-time code (expires in {OTP_TTL_MINUTES} minutes):\n\n"
        f"{otp}\n\n"
        f"If you didn't request this, you can safely ignore this email."
    )
    msg = MIMEText(body)
    msg["Subject"] = "LQ-LegalAI Password Reset Code"
    msg["From"] = from_email
    msg["To"] = to_email

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.sendmail(from_email, [to_email], msg.as_string())
        return True, "A one-time code has been sent to your email."
    except Exception as e:
        print(f"[password reset] Failed to send email to {to_email}: {e}")
        return False, "Couldn't send the code right now. Please try again later."
