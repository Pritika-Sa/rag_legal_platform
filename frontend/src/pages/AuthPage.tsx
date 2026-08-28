import { Alert, Box, Button, IconButton, InputAdornment, Link, Stack, Tab, Tabs, TextField } from "@mui/material";
import Visibility from "@mui/icons-material/Visibility";
import VisibilityOff from "@mui/icons-material/VisibilityOff";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { extractErrorMessage } from "../api/authApi";
import { AuthLayout } from "../layouts/AuthLayout";
import { useLoginMutation, useSignupMutation } from "../hooks/useAuth";

type TabKey = "login" | "signup";

// Mirrors app.py's render_auth_gate st.tabs(["Log In", "Sign Up"]) — one
// page, two tabs, not two routes, so tab-switching behaves exactly like the
// Streamlit version (no navigation, no lost input in the other tab). Forgot
// Password is a separate multi-step route (/forgot-password), not a tab,
// since it's a wizard rather than a single form.
export function AuthPage() {
  const [tab, setTab] = useState<TabKey>("login");

  return (
    <AuthLayout>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="fullWidth" sx={{ mb: 2 }}>
        <Tab label="Log In" value="login" />
        <Tab label="Sign Up" value="signup" />
      </Tabs>
      {tab === "login" && <LoginForm />}
      {tab === "signup" && <SignupForm />}
    </AuthLayout>
  );
}

function LoginForm() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const loginMutation = useLoginMutation();
  const navigate = useNavigate();

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    loginMutation.mutate(
      { email, password },
      { onSuccess: () => navigate("/", { replace: true }) },
    );
  };

  return (
    <Box component="form" onSubmit={handleSubmit}>
      <Stack spacing={2}>
        <TextField label="Email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required fullWidth />
        <TextField
          label="Password"
          type={showPassword ? "text" : "password"}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
          fullWidth
          slotProps={{
            input: {
              endAdornment: (
                <InputAdornment position="end">
                  <IconButton
                    aria-label="toggle password visibility"
                    onClick={() => setShowPassword((prev) => !prev)}
                    edge="end"
                  >
                    {showPassword ? <VisibilityOff /> : <Visibility />}
                  </IconButton>
                </InputAdornment>
              ),
            },
          }}
        />
        {loginMutation.isError && (
          <Alert severity="error">{extractErrorMessage(loginMutation.error, "Invalid email or password.")}</Alert>
        )}
        <Button type="submit" variant="contained" fullWidth loading={loginMutation.isPending}>
          Log In
        </Button>
        <Link component="button" type="button" variant="body2" onClick={() => navigate("/forgot-password")} sx={{ alignSelf: "center" }}>
          Forgot password?
        </Link>
      </Stack>
    </Box>
  );
}

function SignupForm() {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [clientError, setClientError] = useState<string | null>(null);
  const signupMutation = useSignupMutation();
  const navigate = useNavigate();

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setClientError(null);
    // Mirrors app.py's own client-side check before calling auth.create_user
    // (password-length/email-format validation still happens server-side too).
    if (password !== confirmPassword) {
      setClientError("Passwords do not match.");
      return;
    }
    signupMutation.mutate(
      { name, email, password },
      { onSuccess: () => navigate("/", { replace: true }) },
    );
  };

  return (
    <Box component="form" onSubmit={handleSubmit}>
      <Stack spacing={2}>
        <TextField label="Full name" value={name} onChange={(e) => setName(e.target.value)} required fullWidth />
        <TextField label="Email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required fullWidth />
        <TextField
          label="Password"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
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
        {signupMutation.isError && (
          <Alert severity="error">{extractErrorMessage(signupMutation.error, "Could not create account.")}</Alert>
        )}
        <Button type="submit" variant="contained" fullWidth loading={signupMutation.isPending}>
          Create Account
        </Button>
      </Stack>
    </Box>
  );
}
