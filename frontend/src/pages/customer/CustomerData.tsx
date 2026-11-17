import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { ApiError } from "../../api/client";
import { authApi, gdprApi } from "../../api/endpoints";
import { ErrorNote, Section, useToast } from "../../components/ui";
import { useAuth } from "../../auth/AuthContext";

/** Trigger a browser download of an in-memory text payload. */
function saveTextFile(filename: string, text: string): void {
  const blob = new Blob([text], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

/** Customer self-service data controls (Stage E Phase 34): the portal UI
 * for the Phase 28 self-service endpoints `GET /me/export` and
 * `POST /me/erasure`. */
export function CustomerData() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const toast = useToast();
  const [error, setError] = useState<string | null>(null);
  const [exported, setExported] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmText, setConfirmText] = useState("");
  const [busy, setBusy] = useState(false);

  const email = user?.email ?? "";

  async function onExport(): Promise<void> {
    setError(null);
    try {
      const { filename, text } = await gdprApi.exportMyData();
      saveTextFile(filename ?? "brightloop-personal-data.json", text);
      setExported(true);
      toast("Your data was downloaded");
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
    }
  }

  async function onEraseConfirm(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      await gdprApi.eraseMyData();
      // Every session (this one included) is now revoked server-side.
      await authApi.logout();
      navigate("/login");
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : String((err as Error).message));
      setBusy(false);
    }
  }

  // Strict typed confirmation, same contract as the admin Users page.
  const confirmMatches = confirmText.trim() === email && email !== "";

  return (
    <Section title="My data">
      <p className="muted">
        Download everything Brightloop stores about you as one JSON file, or
        erase your account. Erasure anonymizes your account: your email and
        name are removed, your password is destroyed, all your sessions end,
        and this cannot be undone. Financial records are retained for tax
        reasons but no longer reference you personally.
      </p>
      <ErrorNote message={error} />
      <p>
        <button type="button" onClick={() => void onExport()}>
          Download my data
        </button>{" "}
        <button
          type="button"
          onClick={() => {
            setConfirmOpen(true);
            setConfirmText("");
          }}
        >
          Erase my account…
        </button>
      </p>
      {exported && (
        <p className="success-text">
          Your data was downloaded as brightloop-personal-data.json.
        </p>
      )}
      {confirmOpen && (
        <div className="card" style={{ marginTop: "1rem" }}>
          <h3>Erase my account</h3>
          <p>
            This is immediate and irreversible. Type{" "}
            <strong>{email}</strong> to confirm.
          </p>
          <label htmlFor="self-erase-confirm">Confirmation</label>
          <input
            id="self-erase-confirm"
            type="text"
            value={confirmText}
            onChange={(e) => setConfirmText(e.target.value)}
            placeholder={email}
            autoComplete="off"
          />
          <div style={{ marginTop: "0.5rem" }}>
            <button
              type="button"
              disabled={!confirmMatches || busy}
              onClick={() => void onEraseConfirm()}
            >
              {busy ? "Erasing…" : "Erase permanently"}
            </button>{" "}
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setConfirmOpen(false);
                setConfirmText("");
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </Section>
  );
}
