import {
  createContext,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { CheckCircle2, CircleAlert, Inbox } from "lucide-react";

import { formatMoney, titleCase } from "../lib/format";

export function StatusBadge({ value }: { value: string }) {
  return <span className={`badge badge-${value}`}>{titleCase(value)}</span>;
}

export function Money({
  amountMinor,
  currency,
}: {
  amountMinor: number;
  currency: string;
}) {
  return <code>{formatMoney(amountMinor, currency)}</code>;
}

export function ErrorNote({ message }: { message: string | null }) {
  if (message === null) return null;
  return <p className="error-text">{message}</p>;
}

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="card">
      <h2>{title}</h2>
      {children}
    </section>
  );
}

/** Skeleton loading placeholder (Phase 42): replaces the old
 * "Loading …" text with a shimmering block of roughly the same size. */
export function Skeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <div
          key={i}
          className="skeleton skeleton-row"
          style={{ width: `${100 - i * 12}%` }}
        />
      ))}
    </div>
  );
}

/** Empty state with an icon, a title and a teaching hint. */
export function EmptyState({
  title,
  hint,
}: {
  title: string;
  hint?: string;
}) {
  return (
    <div className="empty-state">
      <div className="empty-icon">
        <Inbox size={28} strokeWidth={1.75} />
      </div>
      <div className="empty-title">{title}</div>
      {hint !== undefined && <div className="empty-hint">{hint}</div>}
    </div>
  );
}

/* --- toasts (Phase 42): brief confirmation for completed actions --- */

type Toast = { id: number; message: string; kind: "success" | "error" };

const ToastContext = createContext<(message: string, kind?: Toast["kind"]) => void>(
  () => undefined,
);

export function useToast() {
  return useContext(ToastContext);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);

  const push = useMemo(
    () => (message: string, kind: Toast["kind"] = "success") => {
      const id = Date.now() + Math.random();
      setToasts((current) => [...current, { id, message, kind }]);
      window.setTimeout(() => {
        setToasts((current) => current.filter((t) => t.id !== id));
      }, 4000);
    },
    [],
  );

  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="toast-region" role="status" aria-live="polite">
        {toasts.map((toast) => (
          <div key={toast.id} className={`toast toast-${toast.kind}`}>
            {toast.kind === "success" ? (
              <CheckCircle2 size={16} color="var(--success)" />
            ) : (
              <CircleAlert size={16} color="var(--danger)" />
            )}
            {toast.message}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

/* --- dashboard building blocks (Phase 42) --- */

export function StatCard({
  label,
  value,
  note,
  alert = false,
}: {
  label: string;
  value: ReactNode;
  note?: string;
  alert?: boolean;
}) {
  return (
    <div className={`stat-card${alert ? " alert" : ""}`}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {note !== undefined && <div className="stat-note">{note}</div>}
    </div>
  );
}

/** Horizontal bars for a status->count map; colors reuse the badge
 * semantics so "active" reads green everywhere it appears. */
export function BarList({ data }: { data: Record<string, number> }) {
  const max = Math.max(1, ...Object.values(data));
  const entries = Object.entries(data);
  if (entries.length === 0) {
    return <EmptyState title="Nothing to chart yet" />;
  }
  return (
    <div className="bar-list">
      {entries.map(([key, count]) => (
        <div key={key} className="bar-row">
          <span>{titleCase(key)}</span>
          <span className="bar-track">
            <span
              className={`bar-fill c-${key}`}
              style={{ width: `${(count / max) * 100}%` }}
            />
          </span>
          <span className="bar-count">{count}</span>
        </div>
      ))}
    </div>
  );
}
