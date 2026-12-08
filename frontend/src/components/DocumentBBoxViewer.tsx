"use client";

import { useEffect, useRef, useState } from "react";
import { ZoomIn, ZoomOut, Maximize2 } from "lucide-react";
import { Button } from "@/components/ui/button";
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

const MIN_ZOOM = 1;
const MAX_ZOOM = 6;
const ZOOM_STEP_FACTOR = 1.3; // per wheel notch or click-to-zoom step

// Small, fixed-size fields (an invoice number, a date, a dollar amount)
// render at normal page resolution with no way to get closer -- SPEC's
// 150 DPI source image has real pixel detail to zoom into, but the
// viewer never exposed any way to do so before this. Scroll-to-zoom
// (centered on the cursor) and click-to-zoom-in on empty page area are
// implemented with a plain CSS transform on a wrapper div, not a new
// dependency -- no library in package.json already does this, and the
// interaction is simple enough not to need one.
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

  const containerRef = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState(1);
  // Origin is the point (in 0..1 fractions of the page) currently
  // pinned under the container's center -- scaling and panning are
  // both expressed as "keep this fraction of the page centered."
  const [origin, setOrigin] = useState({ x: 0.5, y: 0.5 });
  const isPanning = useRef(false);
  const panStart = useRef({ x: 0, y: 0, originX: 0.5, originY: 0.5 });

  // Reset zoom/pan whenever the page itself changes (switching pages
  // shouldn't carry over a zoomed-in view of a different page).
  useEffect(() => {
    setZoom(1);
    setOrigin({ x: 0.5, y: 0.5 });
  }, [page.page_number]);

  function clampOrigin(x: number, y: number, z: number) {
    // At zoom z, the visible window covers 1/z of the page in each
    // axis -- the origin can't move so far that the window would show
    // past the page's own edge.
    const half = 1 / z / 2;
    return {
      x: Math.min(1 - half, Math.max(half, x)),
      y: Math.min(1 - half, Math.max(half, y)),
    };
  }

  function zoomAt(clientX: number, clientY: number, factor: number) {
    const el = containerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    // Where the cursor/click sits as a 0..1 fraction of the page,
    // given the current zoom/origin -- the point that should stay
    // fixed under the cursor as zoom changes.
    const fracX = (clientX - rect.left) / rect.width;
    const fracY = (clientY - rect.top) / rect.height;
    const pageX = origin.x + (fracX - 0.5) / zoom;
    const pageY = origin.y + (fracY - 0.5) / zoom;

    setZoom((z) => {
      const nextZoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z * factor));
      setOrigin(clampOrigin(pageX, pageY, nextZoom));
      return nextZoom;
    });
  }

  function handleWheel(e: React.WheelEvent<HTMLDivElement>) {
    e.preventDefault();
    const factor = e.deltaY < 0 ? ZOOM_STEP_FACTOR : 1 / ZOOM_STEP_FACTOR;
    zoomAt(e.clientX, e.clientY, factor);
  }

  function handleImageClick(e: React.MouseEvent<HTMLDivElement>) {
    // A click that landed on a labeled field box already triggered
    // onFocusField via the SVG rect's own onClick (which fires before
    // this div-level handler in capture order is irrelevant here since
    // both are click handlers -- React still calls both, so zoom-in
    // happens in addition to focusing, which reads naturally as "jump
    // to and zoom in on the field I just clicked").
    if (zoom >= MAX_ZOOM) return;
    zoomAt(e.clientX, e.clientY, ZOOM_STEP_FACTOR * 1.4);
  }

  function handlePointerDown(e: React.PointerEvent<HTMLDivElement>) {
    if (zoom <= MIN_ZOOM) return;
    isPanning.current = true;
    panStart.current = { x: e.clientX, y: e.clientY, originX: origin.x, originY: origin.y };
    (e.target as Element).setPointerCapture(e.pointerId);
  }

  function handlePointerMove(e: React.PointerEvent<HTMLDivElement>) {
    if (!isPanning.current) return;
    const el = containerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const dx = (e.clientX - panStart.current.x) / rect.width / zoom;
    const dy = (e.clientY - panStart.current.y) / rect.height / zoom;
    const next = clampOrigin(panStart.current.originX - dx, panStart.current.originY - dy, zoom);
    setOrigin(next);
  }

  function handlePointerUp() {
    isPanning.current = false;
  }

  function resetZoom() {
    setZoom(1);
    setOrigin({ x: 0.5, y: 0.5 });
  }

  // Translate+scale so that `origin` stays centered in the viewport at
  // the current zoom level.
  const transform = `scale(${zoom}) translate(${(0.5 - origin.x) * 100}%, ${(0.5 - origin.y) * 100}%)`;

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-end gap-1">
        <Button size="icon-sm" variant="outline" onClick={() => zoomAt(0, 0, 1 / ZOOM_STEP_FACTOR)}>
          <ZoomOut className="size-3.5" />
        </Button>
        <span className="min-w-12 text-center text-xs text-muted-foreground">
          {Math.round(zoom * 100)}%
        </span>
        <Button size="icon-sm" variant="outline" onClick={() => zoomAt(0, 0, ZOOM_STEP_FACTOR)}>
          <ZoomIn className="size-3.5" />
        </Button>
        <Button size="icon-sm" variant="outline" onClick={resetZoom} title="Reset zoom">
          <Maximize2 className="size-3.5" />
        </Button>
      </div>
      <div
        ref={containerRef}
        className={`relative w-full overflow-hidden rounded border ${
          zoom > MIN_ZOOM ? "cursor-grab active:cursor-grabbing" : "cursor-zoom-in"
        }`}
        onWheel={handleWheel}
        onClick={handleImageClick}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerLeave={handlePointerUp}
      >
        <div
          className="relative w-full origin-center transition-transform duration-100 ease-out"
          style={{ transform }}
        >
          {/* eslint-disable-next-line @next/next/no-img-element -- server-rendered page PNG, not a static asset Next can optimize */}
          <img
            src={pageImageUrl(documentId, page.page_number)}
            alt={`Page ${page.page_number}`}
            className="w-full select-none"
            draggable={false}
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
                  onClick={
                    fieldName
                      ? (e) => {
                          e.stopPropagation();
                          onFocusField(fieldName);
                        }
                      : undefined
                  }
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
      </div>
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
