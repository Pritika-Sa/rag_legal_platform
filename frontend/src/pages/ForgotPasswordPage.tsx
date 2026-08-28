import { Alert, Box, Button, Stack, TextField, Typography } from "@mui/material";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { extractErrorMessage } from "../api/authApi";
import { AuthLayout } from "../layouts/AuthLayout";
import { useForgotPasswordMutation, useResetPasswordMutation, useVerifyOtpMutation } from "../hooks/useAuth";

const RESEND_COOLDOWN_SECONDS = 60;

type Step = "email" | "otp" | "password" | "done";

// Three-step OTP wizard, replacing the old emailed-link flow. Email, OTP,
// and the reset-session token issued after OTP verification all live in
// component state only — never in the URL (the emailed-link version put its
// token in the URL; this is a deliberate improvement, not just a swap).
export function ForgotPasswordPage() {
  const [step, setStep] = useState<Step>("email");
  const [email, setEmail] = useState("");
  const [otp, setOtp] = useState("");
  const [resetSessionToken, setResetSessionToken] = useState("");
  const [cooldown, setCooldown] = useState(0);
  const navigate = useNavigate();

  const forgotMutation = useForgotPasswordMutation();
  const verifyMutation = useVerifyOtpMutation();
  const resetMutation = useResetPasswordMutation();

  useEffect(() => {
    if (cooldown <= 0) return;
    const id = setInterval(() => setCooldown((c) => Math.max(0, c - 1)), 1000);
    return () => clearInterval(id);
  }, [cooldown]);

  const handleSendOtp = (e: React.FormEvent) => {
    e.preventDefault();
    forgotMutation.mutate(email, {
      onSuccess: () => {
        setCooldown(RESEND_COOLDOWN_SECONDS);
        setStep("otp");
      },
    });
  };

  const handleResendOtp = () => {
    if (cooldown > 0) return;
    forgotMutation.mutate(email, { onSuccess: () => setCooldown(RESEND_COOLDOWN_SECONDS) });
  };

  const handleVerifyOtp = (e: React.FormEvent) => {
    e.preventDefault();
    verifyMutation.mutate(
      { email, otp },
      {
        onSuccess: (data) => {
          setResetSessionToken(data.resetSessionToken);
          setStep("password");
        },
      },
    );
  };

  return (
    <AuthLayout>
      {step === "email" && (
        <EmailStep email={email} setEmail={setEmail} onSubmit={handleSendOtp} isPending={forgotMutation.isPending} />
      )}
      {step === "otp" && (
        <OtpStep
          otp={otp}
          setOtp={setOtp}
          onSubmit={handleVerifyOtp}
          onResend={handleResendOtp}
          cooldown={cooldown}
          isPending={verifyMutation.isPending}
          isResending={forgotMutation.isPending}
          error={verifyMutation.isError ? extractErrorMessage(verifyMutation.error, "Invalid OTP.") : null}
        />
      )}
      {step === "password" && (
        <PasswordStep
          resetSessionToken={resetSessionToken}
          resetMutation={resetMutation}
          onSuccess={() => setStep("done")}
        />
      )}
      {step === "done" && (
        <Stack spacing={2}>
          <Alert severity="success">Password reset successfully.</Alert>
          <Button variant="contained" fullWidth onClick={() => navigate("/login", { replace: true })}>
            Back to login
          </Button>
        </Stack>
      )}
    </AuthLayout>
  );
}

function EmailStep({
  email,
  setEmail,
  onSubmit,
  isPending,
}: {
  email: string;
  setEmail: (v: string) => void;
  onSubmit: (e: React.FormEvent) => void;
  isPending: boolean;
}) {
  return (
    <Box component="form" onSubmit={onSubmit}>
      <Typography variant="h6" gutterBottom>
        Forgot Password
      </Typography>
      <Typography variant="body2" sx={{ color: "text.secondary", mb: 2 }}>
        Enter your account email and we&apos;ll send you a one-time code.
      </Typography>
      <Stack spacing={2}>
        <TextField label="Email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required fullWidth />
        <Button type="submit" variant="contained" fullWidth loading={isPending}>
          Send OTP
        </Button>
      </Stack>
    </Box>
  );
}

function OtpStep({
  otp,
  setOtp,
  onSubmit,
  onResend,
  cooldown,
  isPending,
  isResending,
  error,
}: {
  otp: string;
  setOtp: (v: string) => void;
  onSubmit: (e: React.FormEvent) => void;
  onResend: () => void;
  cooldown: number;
  isPending: boolean;
  isResending: boolean;
  error: string | null;
}) {
  return (
    <Box component="form" onSubmit={onSubmit}>
      <Typography variant="h6" gutterBottom>
        Verify OTP
      </Typography>
      <Typography variant="body2" sx={{ color: "text.secondary", mb: 2 }}>
        Enter the 6-digit code we sent to your email. It expires in a few minutes.
      </Typography>
      <Stack spacing={2}>
        <TextField
          label="6-digit OTP"
          value={otp}
          onChange={(e) => setOtp(e.target.value.replace(/\D/g, "").slice(0, 6))}
          slotProps={{ htmlInput: { inputMode: "numeric", pattern: "[0-9]*", maxLength: 6 } }}
          required
          fullWidth
        />
        {error && <Alert severity="error">{error}</Alert>}
        <Button type="submit" variant="contained" fullWidth loading={isPending} disabled={otp.length !== 6}>
          Verify OTP
        </Button>
        <Button variant="text" fullWidth onClick={onResend} disabled={cooldown > 0 || isResending}>
          {cooldown > 0 ? `Resend OTP (${cooldown}s)` : "Resend OTP"}
        </Button>
      </Stack>
    </Box>
  );
}

function PasswordStep({
  resetSessionToken,
  resetMutation,
  onSuccess,
}: {
  resetSessionToken: string;
  resetMutation: ReturnType<typeof useResetPasswordMutation>;
  onSuccess: () => void;
}) {
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [clientError, setClientError] = useState<string | null>(null);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setClientError(null);
    if (newPassword !== confirmPassword) {
      setClientError("Passwords do not match.");
      return;
    }
    resetMutation.mutate({ resetSessionToken, newPassword }, { onSuccess });
  };

  return (
    <Box component="form" onSubmit={handleSubmit}>
      <Typography variant="h6" gutterBottom>
        Create New Password
      </Typography>
      <Stack spacing={2}>
        <TextField
          label="New password"
          type="password"
          value={newPassword}
          onChange={(e) => setNewPassword(e.target.value)}
          helperText="At least 8 characters."
          required
          fullWidth
        />
        <TextField
          label="Confirm password"
          type="password"
          value={confirmPassword}
          onChange={(e) => setConfirmPassword(e.target.value)}
          required
          fullWidth
        />
        {clientError && <Alert severity="error">{clientError}</Alert>}
        {resetMutation.isError && (
          <Alert severity="error">
            {extractErrorMessage(resetMutation.error, "Could not reset password. Please start over.")}
          </Alert>
        )}
        <Button type="submit" variant="contained" fullWidth loading={resetMutation.isPending}>
          Reset Password
        </Button>
      </Stack>
    </Box>
  );
}
