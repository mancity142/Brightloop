import type { ReactNode } from "react";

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
