import { FormEvent, useState } from "react";
import { Link } from "react-router-dom";

import { ApiError } from "../api/client";
import { authApi } from "../api/endpoints";

/** Step 1 of the forgot-password loop (Phase 41): request the email.
 * The backend answers with the same generic message whether or not the
 * account exists (no user enumeration). */
export function ForgotPassword() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await authApi.forgotPassword(email);
      setSent(true);
    } catch (err: unknown) {
      setError(
        err instanceof ApiError ? err.message : String((err as Error).message),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth-box">
      <h1>Forgot your password?</h1>
      {sent ? (
        <>
          <p className="muted">
            If an account exists for that email, a reset link is on its way
            (check the inbox — on the staging stack, Mailpit at
            http://localhost:8025). The link works for a limited time.
          </p>
          <Link to="/login">Back to login</Link>
        </>
      ) : (
        <form onSubmit={onSubmit}>
          <label>
            Email
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete="email"
              required
            />
          </label>
          {error !== null && <p className="error-text">{error}</p>}
          <button type="submit" disabled={busy}>
            {busy ? "Sending…" : "Send reset link"}
          </button>
        </form>
      )}
      <p className="muted">
        Remembered it? <Link to="/login">Back to login</Link>
      </p>
    </div>
  );
}
