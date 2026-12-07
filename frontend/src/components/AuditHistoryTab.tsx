"use client";

import { useEffect, useState } from "react";
import { getInvoiceAudit, type AuditLogEntry } from "@/lib/api";

// Both old_values/new_values are flat dicts of field-name -> serialized
// value (confirmed live from a real PATCH correction's audit row) -- a
// correction touching line items nests those changes under a
// "line_items" key instead (confirmed from invoices.py's own
// audit_old_values shape), rendered as a secondary indented list.
function renderDiff(entry: AuditLogEntry) {
  const oldValues = entry.old_values ?? {};
  const newValues = entry.new_values ?? {};
  const fieldNames = Object.keys(oldValues).filter((k) => k !== "line_items");
  const lineItemChanges = oldValues["line_items"] as Record<string, unknown> | undefined;

  return (
    <div className="flex flex-col gap-1">
      {fieldNames.map((field) => (
        <div key={field} className="text-sm">
          <span className="text-muted-foreground">{field}:</span>{" "}
          <span>{String(oldValues[field] ?? "—")}</span>
          <span className="text-muted-foreground"> → </span>
          <span>{String(newValues[field] ?? "—")}</span>
        </div>
      ))}
      {lineItemChanges && (
        <div className="ml-4 flex flex-col gap-1 border-l pl-2">
          {Object.entries(lineItemChanges).map(([lineOrder, change]) => (
            <div key={lineOrder} className="text-xs text-muted-foreground">
              line {lineOrder}: {JSON.stringify(change)}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function AuditHistoryTab({ invoiceId }: { invoiceId: string }) {
  const [entries, setEntries] = useState<AuditLogEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getInvoiceAudit(invoiceId)
      .then((data) => {
        if (!cancelled) setEntries(data.items);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load audit history");
      });
    return () => {
      cancelled = true;
    };
  }, [invoiceId]);

  if (error) {
    return <p className="text-sm text-destructive">Could not load audit history: {error}</p>;
  }

  if (!entries) {
    return <p className="text-sm text-muted-foreground">Loading audit history…</p>;
  }

  if (entries.length === 0) {
    return <p className="text-sm text-muted-foreground">No corrections recorded yet.</p>;
  }

  return (
    <ul className="flex flex-col gap-3">
      {entries.map((entry) => (
        <li key={entry.id} className="rounded border p-3">
          <div className="mb-1 flex items-center justify-between text-xs text-muted-foreground">
            <span>
              {entry.event_type} by {entry.actor}
            </span>
            <span>{new Date(entry.created_at).toLocaleString()}</span>
          </div>
          {renderDiff(entry)}
          {entry.notes && <p className="mt-1 text-xs text-muted-foreground">{entry.notes}</p>}
        </li>
      ))}
    </ul>
  );
}
