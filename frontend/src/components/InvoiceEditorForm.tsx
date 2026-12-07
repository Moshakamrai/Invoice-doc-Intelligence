"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import {
  correctInvoice,
  isSpreadsheetFieldMeta,
  type FieldMeta,
  type InvoiceCorrection,
  type InvoiceDetail,
} from "@/lib/api";

const HEADER_FIELDS = [
  "invoice_number",
  "invoice_date",
  "supplier_name",
  "customer_name",
  "currency",
  "subtotal",
  "tax",
  "total",
] as const;

type HeaderField = (typeof HEADER_FIELDS)[number];

function confidenceBadgeVariant(confidence: number): "default" | "secondary" | "destructive" {
  if (confidence >= 0.9) return "default";
  if (confidence >= 0.75) return "secondary";
  return "destructive";
}

function confidenceBadgeLabel(confidence: number): string {
  if (confidence >= 0.9) return "high";
  if (confidence >= 0.75) return "medium";
  return "low";
}

interface InvoiceEditorFormProps {
  invoices: InvoiceDetail[];
  activeInvoiceIndex: number;
  onSelectInvoice: (index: number) => void;
  focusedFieldName: string | null;
  onFocusField: (fieldName: string | null) => void;
  onSaved: () => void;
}

export function InvoiceEditorForm({
  invoices,
  activeInvoiceIndex,
  onSelectInvoice,
  focusedFieldName,
  onFocusField,
  onSaved,
}: InvoiceEditorFormProps) {
  const invoice = invoices[activeInvoiceIndex];
  const [values, setValues] = useState<Record<HeaderField, string>>(() =>
    HEADER_FIELDS.reduce((acc, field) => ({ ...acc, [field]: invoice?.[field] ?? "" }), {} as Record<HeaderField, string>),
  );
  const [dismissedSuggestions, setDismissedSuggestions] = useState<Set<string>>(new Set());
  const [verify, setVerify] = useState(false);
  const [isSaving, setIsSaving] = useState(false);

  // Reset local edit state whenever the selected invoice changes (switching
  // segments or an external refresh) -- never carry stale unsaved edits
  // from one invoice into another.
  useEffect(() => {
    setValues(
      HEADER_FIELDS.reduce(
        (acc, field) => ({ ...acc, [field]: invoice?.[field] ?? "" }),
        {} as Record<HeaderField, string>,
      ),
    );
    setDismissedSuggestions(new Set());
    setVerify(false);
  }, [invoice]);

  if (!invoice) {
    return <p className="text-sm text-muted-foreground">No invoice selected.</p>;
  }
  // Re-bound so closures defined below (handleSave, renderField) capture a
  // provably-non-null reference -- TypeScript doesn't narrow `invoice`
  // itself across the nested function declarations below this guard.
  const activeInvoice = invoice;

  const isSpreadsheet = activeInvoice.extraction_method === "SPREADSHEET";

  function acceptSuggestion(field: HeaderField, proposed: string) {
    setValues((prev) => ({ ...prev, [field]: proposed }));
  }

  function dismissSuggestion(field: HeaderField) {
    setDismissedSuggestions((prev) => new Set(prev).add(field));
  }

  async function handleSave() {
    const correction: InvoiceCorrection = {};
    for (const field of HEADER_FIELDS) {
      const current = activeInvoice[field] ?? "";
      if (values[field] !== current) {
        correction[field] = values[field] === "" ? null : values[field];
      }
    }
    if (Object.keys(correction).length === 0 && !verify) {
      toast.info("No changes to save");
      return;
    }
    if (verify) correction.verify = true;

    setIsSaving(true);
    try {
      await correctInvoice(activeInvoice.id, correction);
      toast.success("Saved");
      onSaved();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Save failed");
    } finally {
      setIsSaving(false);
    }
  }

  function renderField(field: HeaderField) {
    const meta: FieldMeta | undefined = activeInvoice.field_metadata[field];
    const isFocused = focusedFieldName === field;
    const isSpreadsheetMeta = meta ? isSpreadsheetFieldMeta(meta) : false;

    const showSuggestion =
      meta &&
      !isSpreadsheetMeta &&
      !isSpreadsheetFieldMeta(meta) &&
      meta.status === "rejected_ungrounded" &&
      meta.proposed &&
      !dismissedSuggestions.has(field);

    return (
      <div
        key={field}
        className={`flex flex-col gap-1 rounded p-2 ${isFocused ? "bg-primary/10 ring-1 ring-primary" : ""}`}
        onClick={() => onFocusField(field)}
      >
        <div className="flex items-center justify-between">
          <Label htmlFor={field} className="text-xs uppercase text-muted-foreground">
            {field.replace(/_/g, " ")}
          </Label>
          {meta && !isSpreadsheetFieldMeta(meta) && (
            <div className="flex items-center gap-1.5">
              <Badge variant={confidenceBadgeVariant(meta.confidence)}>
                {confidenceBadgeLabel(meta.confidence)}
              </Badge>
              {meta.method && <Badge variant="outline">{meta.method}</Badge>}
              {meta.evidence && (
                <Tooltip>
                  <TooltipTrigger className="rounded-full">
                    <Badge variant="secondary">evidence</Badge>
                  </TooltipTrigger>
                  <TooltipContent>{meta.evidence}</TooltipContent>
                </Tooltip>
              )}
            </div>
          )}
          {meta && isSpreadsheetFieldMeta(meta) && meta.mapped_columns[field] && (
            <span className="text-xs text-muted-foreground">
              from column: {meta.mapped_columns[field]}
            </span>
          )}
        </div>
        <Input
          id={field}
          value={values[field]}
          onChange={(e) => setValues((prev) => ({ ...prev, [field]: e.target.value }))}
          onFocus={() => onFocusField(field)}
        />
        {showSuggestion && !isSpreadsheetFieldMeta(meta!) && (
          <div className="flex items-center gap-2 rounded border border-dashed border-muted-foreground/50 p-2 text-xs">
            <span className="text-muted-foreground">
              Ungrounded suggestion: <strong>{meta!.proposed}</strong>
            </span>
            <Button
              size="sm"
              variant="outline"
              onClick={(e) => {
                e.stopPropagation();
                acceptSuggestion(field, meta!.proposed!);
              }}
            >
              Accept
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={(e) => {
                e.stopPropagation();
                dismissSuggestion(field);
              }}
            >
              Dismiss
            </Button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      {invoices.length > 1 && (
        <Tabs value={String(activeInvoiceIndex)} onValueChange={(v) => onSelectInvoice(Number(v))}>
          <TabsList>
            {invoices.map((inv, i) => (
              <TabsTrigger key={inv.id} value={String(i)}>
                {inv.invoice_number ?? `Segment ${i + 1}`}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      )}

      {isSpreadsheet && (
        <p className="text-xs text-muted-foreground">
          Spreadsheet-sourced invoice: fields are mapped from column headers, not
          grounded against a located position in the source — no confidence/
          evidence is available for this extraction method.
        </p>
      )}

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {HEADER_FIELDS.map(renderField)}
      </div>

      <div className="flex items-center gap-2">
        <Checkbox id="verify" checked={verify} onCheckedChange={(v) => setVerify(v === true)} />
        <Label htmlFor="verify" className="text-sm">
          Mark as manually verified
        </Label>
      </div>

      <Button onClick={() => void handleSave()} disabled={isSaving}>
        {isSaving ? "Saving…" : "Save"}
      </Button>
    </div>
  );
}
