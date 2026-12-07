"use client";

import { useEffect, useState } from "react";
import {
  getDocumentPage,
  pageImageUrl,
  type DocumentPageDetail,
  type FieldMeta,
  type InvoiceDetail,
} from "@/lib/api";
import { isSpreadsheetFieldMeta } from "@/lib/api";

interface DocumentBBoxViewerProps {
  documentId: string;
  fileKind: string;
  totalPages: number;
  invoice: InvoiceDetail | null;
  focusedFieldName: string | null;
  onFocusField: (fieldName: string | null) => void;
  // M13: lets a link from /search or /cross-verify open the viewer
  // directly on a specific page instead of always page 1.
  initialPage?: number;
}

const SPREADSHEET_KINDS = new Set(["XLSX", "XLS", "CSV"]);

// Reverse lookup: bbox string -> field name, built from the active
// invoice's own field_metadata (layout_blocks has no field association --
// a clicked box can only be matched back to a field by comparing bboxes
// against what this invoice's own fields recorded).
function buildBboxFieldIndex(invoice: InvoiceDetail | null): Map<string, string> {
  const index = new Map<string, string>();
  if (!invoice) return index;
  for (const [fieldName, meta] of Object.entries(invoice.field_metadata)) {
    if (isSpreadsheetFieldMeta(meta)) continue;
    if (meta.bbox) index.set(meta.bbox.join(","), fieldName);
  }
  return index;
}

function PdfPageView({
  documentId,
  page,
  invoice,
  focusedFieldName,
  onFocusField,
}: {
  documentId: string;
  page: DocumentPageDetail;
  invoice: InvoiceDetail | null;
  focusedFieldName: string | null;
  onFocusField: (fieldName: string | null) => void;
}) {
  const bboxFieldIndex = buildBboxFieldIndex(invoice);
  const focusedMeta =
    invoice && focusedFieldName ? invoice.field_metadata[focusedFieldName] : undefined;
  const focusedBbox =
    focusedMeta && !isSpreadsheetFieldMeta(focusedMeta) ? focusedMeta.bbox : null;
  const focusedOnThisPage = focusedMeta && !isSpreadsheetFieldMeta(focusedMeta)
    ? focusedMeta.page === page.page_number
    : false;

  return (
    <div className="relative w-full">
      {/* eslint-disable-next-line @next/next/no-img-element -- server-rendered page PNG, not a static asset Next can optimize */}
      <img
        src={pageImageUrl(documentId, page.page_number)}
        alt={`Page ${page.page_number}`}
        className="w-full rounded border"
      />
      <svg
        viewBox="0 0 1 1"
        preserveAspectRatio="none"
        className="absolute inset-0 h-full w-full"
      >
        {page.layout_blocks.map((block, i) => {
          const fieldName = bboxFieldIndex.get(block.bbox.join(","));
          const [x1, y1, x2, y2] = block.bbox;
          return (
            <rect
              key={i}
              x={x1}
              y={y1}
              width={x2 - x1}
              height={y2 - y1}
              className={fieldName ? "cursor-pointer" : ""}
              fill="transparent"
              stroke={fieldName ? "oklch(0.6 0.15 250 / 0.4)" : "transparent"}
              strokeWidth={0.002}
              onClick={fieldName ? () => onFocusField(fieldName) : undefined}
            />
          );
        })}
        {focusedOnThisPage && focusedBbox && (
          <rect
            x={focusedBbox[0]}
            y={focusedBbox[1]}
            width={focusedBbox[2] - focusedBbox[0]}
            height={focusedBbox[3] - focusedBbox[1]}
            fill="oklch(0.75 0.18 70 / 0.25)"
            stroke="oklch(0.65 0.2 70)"
            strokeWidth={0.004}
          />
        )}
      </svg>
    </div>
  );
}

function SpreadsheetSheetView({ page }: { page: DocumentPageDetail }) {
  // No per-cell bbox data exists for spreadsheet pages (layout_blocks is
  // always empty) -- SPEC's "table with highlighted cells" is rendered
  // as a plain table from raw_text's already-parsed rows, no cell
  // highlighting, since there's nothing to highlight against (Decision
  // D1 in the M12 plan; see PROGRESS.md's known limitations).
  const lines = (page.raw_text ?? "").split("\n").filter(Boolean);
  return (
    <div className="rounded border p-4">
      <p className="mb-2 text-xs text-muted-foreground">
        {page.sheet_name} (rows {page.row_start}–{page.row_end})
      </p>
      <table className="w-full text-sm">
        <tbody>
          {lines.map((line, i) => (
            <tr key={i} className="border-b last:border-0">
              <td className="py-1">{line}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function DocumentBBoxViewer({
  documentId,
  fileKind,
  totalPages,
  invoice,
  focusedFieldName,
  onFocusField,
  initialPage,
}: DocumentBBoxViewerProps) {
  const isSpreadsheet = SPREADSHEET_KINDS.has(fileKind);
  const [pages, setPages] = useState<Record<number, DocumentPageDetail>>({});
  const [activePage, setActivePage] = useState(initialPage ?? 1);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (isSpreadsheet) return;
    if (pages[activePage]) return;
    let cancelled = false;
    getDocumentPage(documentId, activePage)
      .then((page) => {
        if (!cancelled) setPages((prev) => ({ ...prev, [activePage]: page }));
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load page");
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, activePage, isSpreadsheet, pages]);

  // Spreadsheets: load every page up front (bounded by total_pages, small
  // for this project's real documents) to build the sheet-tab list -- no
  // single "current page" concept the way a PDF has.
  useEffect(() => {
    if (!isSpreadsheet) return;
    let cancelled = false;
    Promise.all(
      Array.from({ length: totalPages }, (_, i) => getDocumentPage(documentId, i + 1)),
    )
      .then((allPages) => {
        if (cancelled) return;
        const byNumber: Record<number, DocumentPageDetail> = {};
        for (const p of allPages) byNumber[p.page_number] = p;
        setPages(byNumber);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load sheets");
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, totalPages, isSpreadsheet]);

  // Jump to whichever page the focused field's evidence lives on.
  useEffect(() => {
    if (isSpreadsheet || !invoice || !focusedFieldName) return;
    const meta = invoice.field_metadata[focusedFieldName];
    if (meta && !isSpreadsheetFieldMeta(meta) && meta.page) {
      setActivePage(meta.page);
    }
  }, [focusedFieldName, invoice, isSpreadsheet]);

  if (error) {
    return <p className="text-sm text-destructive">Could not load document: {error}</p>;
  }

  if (isSpreadsheet) {
    const sheetPages = Object.values(pages).sort((a, b) => a.page_number - b.page_number);
    if (sheetPages.length === 0) {
      return <p className="text-sm text-muted-foreground">Loading sheets…</p>;
    }
    return (
      <div className="flex flex-col gap-4">
        {sheetPages.map((page) => (
          <SpreadsheetSheetView key={page.page_number} page={page} />
        ))}
      </div>
    );
  }

  const page = pages[activePage];
  return (
    <div className="flex flex-col gap-3">
      {!page ? (
        <p className="text-sm text-muted-foreground">Loading page…</p>
      ) : (
        <PdfPageView
          documentId={documentId}
          page={page}
          invoice={invoice}
          focusedFieldName={focusedFieldName}
          onFocusField={onFocusField}
        />
      )}
      {totalPages > 1 && (
        <div className="flex flex-wrap gap-2">
          {Array.from({ length: totalPages }, (_, i) => i + 1).map((pageNumber) => (
            <button
              key={pageNumber}
              onClick={() => setActivePage(pageNumber)}
              className={`rounded border px-2 py-1 text-xs ${
                pageNumber === activePage ? "border-primary bg-primary/10" : "border-border"
              }`}
            >
              {pageNumber}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

// Re-exported for FieldMeta's consumers elsewhere in the inspector.
export type { FieldMeta };
