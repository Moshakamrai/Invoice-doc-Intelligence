"use client";

import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { getValidationIssues, type ValidationIssueOut } from "@/lib/api";

const SEVERITY_VARIANT: Record<
  ValidationIssueOut["severity"],
  "default" | "secondary" | "destructive" | "outline"
> = {
  INFO: "secondary",
  WARNING: "outline",
  ERROR: "destructive",
  CRITICAL: "destructive",
};

interface ValidationBadgeListProps {
  documentId: string;
  refreshKey: number;
  focusedFieldName: string | null;
  onFocusField: (fieldName: string | null) => void;
}

export function ValidationBadgeList({
  documentId,
  refreshKey,
  focusedFieldName,
  onFocusField,
}: ValidationBadgeListProps) {
  const [issues, setIssues] = useState<ValidationIssueOut[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getValidationIssues({ document_id: documentId })
      .then((data) => {
        if (!cancelled) setIssues(data.items);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load issues");
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, refreshKey]);

  if (error) {
    return <p className="text-sm text-destructive">Could not load validation issues: {error}</p>;
  }

  if (!issues) {
    return <p className="text-sm text-muted-foreground">Loading validation issues…</p>;
  }

  if (issues.length === 0) {
    return <p className="text-sm text-muted-foreground">No validation issues.</p>;
  }

  return (
    <ul className="flex flex-col gap-2">
      {issues.map((issue) => {
        const clickable = issue.field_name !== null;
        const isFocused = clickable && issue.field_name === focusedFieldName;
        return (
          <li
            key={issue.id}
            className={`flex items-start gap-2 rounded border p-2 text-sm ${
              clickable ? "cursor-pointer" : ""
            } ${isFocused ? "bg-primary/10 ring-1 ring-primary" : ""} ${
              issue.is_resolved ? "opacity-50" : ""
            }`}
            onClick={clickable ? () => onFocusField(issue.field_name) : undefined}
          >
            <Badge variant={SEVERITY_VARIANT[issue.severity]}>{issue.severity}</Badge>
            <div className="flex flex-col">
              <span className="text-xs text-muted-foreground">{issue.rule_code}</span>
              <span>{issue.message}</span>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
