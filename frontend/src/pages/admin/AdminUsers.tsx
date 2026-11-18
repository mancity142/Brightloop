import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { ApiError } from "../../api/client";
import { gdprApi } from "../../api/endpoints";
import type { ErasureResult, User } from "../../api/types";
import { ErrorNote, Section, Skeleton, useToast } from "../../components/ui";
import { formatDate, titleCase } from "../../lib/format";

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

export function AdminUsers() {
  const toast = useToast();
  const [users, setUsers] = useState<User[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  /** Draft of the search box; applied on submit. */
  const [query, setQuery] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  /** The user whose erasure is being confirmed (typed confirmation). */
  const [erasing, setErasing] = useState<User | null>(null);
  const [confirmText, setConfirmText] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [erased, setErased] = useState<ErasureResult | null>(null);

  const load = useCallback((q: string) => {
    let cancelled = false;
    gdprApi
      .listUsers(0, 100, q === "" ? undefined : q)
      .then((list) => {
        if (!cancelled) setUsers(list);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoadError(
            err instanceof ApiError ? err.message : String((err as Error).message),
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => load(""), [load]);

  async function onExport(user: User): Promise<void> {
    setActionError(null);
    setErased(null);
    try {
      const { filename, text } = await gdprApi.exportUser(user.id);
      saveTextFile(filename ?? "brightloop-personal-data.json", text);
      toast(`Data exported (${user.email})`);
    } catch (err: unknown) {
      setActionError(
        err instanceof ApiError ? err.message : String((err as Error).message),
      );
    }
  }

  function startErase(user: User): void {
    setErased(null);
    setActionError(null);
    setErasing(user);
    setConfirmText("");
  }

  async function onEraseConfirm(): Promise<void> {
    if (erasing === null) return;
    setBusy(true);
    setActionError(null);
    try {
      const result = await gdprApi.eraseUser(erasing.id);
      setErased(result);
      setErasing(null);
      setConfirmText("");
      load(activeQuery);
    } catch (err: unknown) {
      setActionError(
        err instanceof ApiError ? err.message : String((err as Error).message),
      );
    } finally {
      setBusy(false);
    }
  }

  if (loadError !== null) return <ErrorNote message={loadError} />;
  if (users === null) return <Skeleton rows={4} />;

  // Strict match: an irreversible action deserves an exact confirmation.
  const confirmMatches = erasing !== null && confirmText.trim() === erasing.email;

  return (
    <Section title="Users — data export & erasure">
      <p className="muted">
        Export downloads everything stored about the user (one JSON file).
        Erasure anonymizes the account — financial records are retained for
        tax reasons, sessions are revoked server-side, and the action cannot
        be undone.
      </p>
      {erased !== null && (
        <p className="success-text">
          Erased: the account is now <code>{erased.anonymized_email}</code> and
          all its sessions were revoked.
        </p>
      )}
      <ErrorNote message={actionError} />
      <form
        className="user-search"
        onSubmit={(e) => {
          e.preventDefault();
          const q = query.trim();
          setActiveQuery(q);
          load(q);
        }}
      >
        <label htmlFor="user-search">Search</label>
        <input
          id="user-search"
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="email or full-name substring"
          autoComplete="off"
        />
        <button type="submit">Search</button>
      </form>
      <table>
        <thead>
          <tr>
            <th>Email</th>
            <th>Name</th>
            <th>Role</th>
            <th>Active</th>
            <th>Joined</th>
            <th>Billing</th>
            <th>Data actions</th>
          </tr>
        </thead>
        <tbody>
          {users.map((user) => (
            <tr key={user.id}>
              <td>{user.email}</td>
              <td>{user.full_name === "" ? <span className="muted">—</span> : user.full_name}</td>
              <td>{titleCase(user.role)}</td>
              <td>{user.is_active ? "yes" : "no"}</td>
              <td>{formatDate(user.created_at ?? null)}</td>
              <td>
                {user.role === "customer" ? (
                  <Link to={`/admin/customers/${user.id}`}>View 360</Link>
                ) : (
                  <span className="muted">—</span>
                )}
              </td>
              <td>
                <button type="button" onClick={() => void onExport(user)}>
                  Export data
                </button>{" "}
                {user.role !== "admin" && user.is_active && (
                  <button type="button" onClick={() => startErase(user)}>
                    Erase…
                  </button>
                )}
              </td>
            </tr>
          ))}
          {users.length === 0 && (
            <tr>
              <td colSpan={7} className="muted">
                No users found.
              </td>
            </tr>
          )}
        </tbody>
      </table>
      {erasing !== null && (
        <div className="card" style={{ marginTop: "1rem" }}>
          <h3>Erase {erasing.email}</h3>
          <p>
            This anonymizes the account immediately: the email and name are
            gone, the password is destroyed, every session dies. It cannot be
            undone. Type <strong>{erasing.email}</strong> to confirm.
          </p>
          <label htmlFor="erase-confirm">Confirmation</label>
          <input
            id="erase-confirm"
            type="text"
            value={confirmText}
            onChange={(e) => setConfirmText(e.target.value)}
            placeholder={erasing.email}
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
                setErasing(null);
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
