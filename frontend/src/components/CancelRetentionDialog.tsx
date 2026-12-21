import { useState } from "react";

import { ApiError } from "../api/client";
import { subscriptionsApi } from "../api/endpoints";
import type {
  CancellationFeedback,
  CancellationReason,
  Subscription,
} from "../api/types";
import { ErrorNote } from "./ui";

const REASONS: { value: CancellationReason; label: string }[] = [
  { value: "too_expensive", label: "It is too expensive" },
  { value: "missing_features", label: "It is missing features I need" },
  { value: "switching_competitor", label: "I am switching to a competitor" },
  { value: "temporary_pause", label: "I just need a temporary break" },
  { value: "other", label: "Another reason" },
];

/** Self-serve cancellation with a reason capture and a save offer.
 *
 * Leaving is never one click: the customer tells us why, and can accept the
 * configured save action (pause or a retention discount) before the final
 * cancellation is scheduled for the end of the paid period. */
export function CancelRetentionDialog({
  subscription,
  onClose,
  onDone,
}: {
  subscription: Subscription;
  onClose: () => void;
  onDone: (result: CancellationFeedback) => void | Promise<void>;
}) {
  const [reason, setReason] = useState<CancellationReason>("too_expensive");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(acceptSave: boolean): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const result = await subscriptionsApi.cancellation(subscription.id, {
        reason,
        feedback: feedback.trim() === "" ? null : feedback.trim(),
        accept_save_action: acceptSave,
      });
      await onDone(result);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : String((err as Error).message),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card" style={{ marginTop: "1rem" }} role="dialog" aria-label="Cancel subscription">
      <h3>Before you go…</h3>
      <p className="muted">
        Subscription <code>{subscription.id.slice(0, 8)}</code>. Tell us why
        you are leaving — it helps us improve.
      </p>
      <ErrorNote message={error} />

      <label htmlFor="cancel-reason">Reason</label>
      <select
        id="cancel-reason"
        value={reason}
        disabled={busy}
        onChange={(event) =>
          setReason(event.target.value as CancellationReason)
        }
      >
        {REASONS.map((item) => (
          <option key={item.value} value={item.value}>
            {item.label}
          </option>
        ))}
      </select>

      <label htmlFor="cancel-feedback">Anything else? (optional)</label>
      <textarea
        id="cancel-feedback"
        rows={3}
        maxLength={1000}
        value={feedback}
        disabled={busy}
        onChange={(event) => setFeedback(event.target.value)}
        placeholder="What could we have done better?"
      />

      <div style={{ marginTop: "0.75rem" }}>
        <button
          type="button"
          disabled={busy}
          onClick={() => void submit(true)}
        >
          {busy ? "Working…" : "Accept our save offer"}
        </button>{" "}
        <button
          type="button"
          disabled={busy}
          onClick={() => void submit(false)}
        >
          Cancel at period end
        </button>{" "}
        <button type="button" disabled={busy} onClick={onClose}>
          Keep my subscription
        </button>
      </div>
      <p className="muted">
        The save offer pauses your subscription for the remainder of the
        current period (or applies a retention discount, depending on the
        offer). Cancellation always takes effect at the end of the period you
        already paid for.
      </p>
    </div>
  );
}
