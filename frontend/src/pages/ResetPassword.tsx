import { FormEvent, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { ApiError } from "../api/client";
import { authApi } from "../api/endpoints";

/** Closes the forgot-password loop (Phase 41): the emailed link lands
 * here with ?token=..., the user picks a new password. */
export function ResetPassword() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const token = params.get("token") ?? "";
  const [password, setPassword] = useState("");
  const [done, setDone] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await authApi.resetPassword(token, password);
      setDone(true);
    } catch (err: unknown) {
      setError(
        err instanceof ApiError ? err.message : String((err as Error).message),
      );
    } finally {
      setBusy(false);
    }
  }

  if (token === "") {
    return (
      <div className="auth-box">
        <h1>Reset your password</h1>
        <p className="muted">
          This link is missing its token. Request a fresh email from the{" "}
          <Link to="/login">login page</Link>.
        </p>
      </div>
    );
  }

  if (done) {
    return (
      <div className="auth-box">
        <h1>Password updated</h1>
        <p className="muted">Your password was changed. You can sign in now.</p>
        <button type="button" onClick={() => navigate("/login")}>
          Go to login
        </button>
      </div>
    );
  }

  return (
    <div className="auth-box">
      <h1>Reset your password</h1>
      <form onSubmit={onSubmit}>
        <label>
          New password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            required
          />
        </label>
        {error !== null && <p className="error-text">{error}</p>}
        <button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Set new password"}
        </button>
      </form>
      <p className="muted">
        Remembered it? <Link to="/login">Back to login</Link>
      </p>
    </div>
  );
}
