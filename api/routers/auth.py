import logging

from fastapi import APIRouter, Depends, HTTPException, Response, status

from api.config import AUTH_COOKIE_NAME, IS_PRODUCTION, JWT_EXPIRE_DAYS
from api.deps import get_current_user
from api.schemas.auth import (
    DeleteAccountRequest,
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    ResetPasswordRequest,
    SignupRequest,
    UserResponse,
    VerifyOtpRequest,
    VerifyOtpResponse,
)
from api.security import create_access_token
from database import auth, crud

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

_COOKIE_MAX_AGE = JWT_EXPIRE_DAYS * 24 * 60 * 60


def _set_session_cookie(response: Response, user: dict) -> None:
    token = create_access_token(user)
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=IS_PRODUCTION,
        samesite="lax",
        max_age=_COOKIE_MAX_AGE,
        path="/",
    )


@router.post("/signup", response_model=UserResponse)
def signup(body: SignupRequest, response: Response):
    try:
        user = auth.create_user(body.name, body.email, body.password)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    _set_session_cookie(response, user)
    return user


@router.post("/login", response_model=UserResponse)
def login(body: LoginRequest, response: Response):
    user = auth.authenticate(body.email, body.password)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")

    _set_session_cookie(response, user)
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response):
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")


@router.post("/forgot-password", response_model=MessageResponse)
def forgot_password(body: ForgotPasswordRequest):
    result = auth.request_password_reset_otp(body.email)
    if result:
        _user_id, _name, otp = result
        auth.send_otp_email(body.email.strip().lower(), otp)
    # Same message whether or not the email is registered (or currently
    # rate-limited) — mirrors the previous link-based flow's anti-enumeration
    # behavior exactly.
    return {"message": "If an account exists for that email, a one-time code has been sent to it."}


_OTP_ERROR_DETAIL = {
    "invalid": "Invalid OTP.",
    "expired": "OTP expired. Please request a new OTP.",
    "too_many_attempts": "Too many failed attempts. Please request a new OTP.",
}


@router.post("/verify-otp", response_model=VerifyOtpResponse)
def verify_otp(body: VerifyOtpRequest):
    result = auth.verify_password_reset_otp(body.email, body.otp)
    if result["status"] != "success":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_OTP_ERROR_DETAIL.get(result["status"], "Invalid OTP."),
        )
    return {"resetSessionToken": result["reset_session_token"]}


@router.post("/reset-password", response_model=MessageResponse)
def reset_password(body: ResetPasswordRequest):
    ok, error = auth.reset_password_with_session_token(body.reset_session_token, body.new_password)
    if not ok:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error)
    return {"message": "Password reset successfully. You can now log in."}


@router.get("/me", response_model=UserResponse)
def me(current_user: dict = Depends(get_current_user)):
    return current_user


@router.post("/delete-account", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(body: DeleteAccountRequest, response: Response, current_user: dict = Depends(get_current_user)):
    """Password re-verification is the authorization check here, in place of
    an ownership lookup (there's no other account to compare against - the
    JWT already scopes this to current_user's own id, so this can never
    delete another user's account). 403, not 401, on a wrong password:
    apiClient's response interceptor (frontend/src/api/client.ts) treats any
    401 as "session expired" and force-redirects to /login, which would
    yank the user away before they ever saw the "incorrect password"
    message."""
    if not auth.verify_password(current_user["id"], body.password):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Incorrect password.")

    try:
        crud.delete_user_account(current_user["id"])
    except Exception:
        logger.exception(f"Account deletion failed for user {current_user['id']}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Account deletion failed. Please try again.",
        )

    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
