/**
 * Mirrors backend/app/constants.py's enum-like tuples and
 * backend/app/config.py's upload defaults by hand -- no shared build
 * step between the two languages (see CLAUDE.md's "Conventions").
 */

export const FILE_KINDS = ["PDF", "IMAGE", "XLSX", "XLS", "CSV", "UNKNOWN"] as const;
export type FileKind = (typeof FILE_KINDS)[number];

export const DOCUMENT_STATUSES = [
  "QUEUED",
  "PROCESSING",
  "COMPLETED",
  "NEEDS_REVIEW",
  "FAILED",
  "CORRUPTED",
  "DUPLICATE",
] as const;
export type DocumentStatus = (typeof DOCUMENT_STATUSES)[number];

// Mirrors backend/app/services/sse.py's TERMINAL_STATUSES exactly -- a
// document in one of these will never emit another progress event.
export const TERMINAL_STATUSES: readonly DocumentStatus[] = [
  "COMPLETED",
  "NEEDS_REVIEW",
  "FAILED",
  "CORRUPTED",
  "DUPLICATE",
];

export const PIPELINE_STAGES = [
  "INGEST",
  "PAGE_EXTRACTION",
  "SEGMENTATION",
  "FIELD_EXTRACTION",
  "VALIDATION",
  "INDEXING",
  "DONE",
] as const;
export type PipelineStage = (typeof PIPELINE_STAGES)[number];

// shadcn Badge variants this project's style registers: default, secondary,
// destructive, outline, success. Mapped per status for the live queue /
// review queue.
export const STATUS_BADGE_VARIANT: Record<
  DocumentStatus,
  "default" | "secondary" | "destructive" | "outline" | "success"
> = {
  QUEUED: "outline",
  PROCESSING: "default",
  COMPLETED: "success",
  NEEDS_REVIEW: "secondary",
  FAILED: "destructive",
  CORRUPTED: "destructive",
  DUPLICATE: "outline",
};

// Client-side hints only (CLAUDE.md M11 decision D5) -- the gatekeeper
// (backend/app/services/ingest.py) is the real authority on size/count;
// these just give instant feedback for an obviously-wrong file before a
// round trip. Mirrors config.py's max_file_mb/max_files_per_request
// defaults; override server-side config independently if ever changed.
export const MAX_UPLOAD_FILE_MB = 500;
export const MAX_UPLOAD_FILES = 50;

// Extensions accepted per file_kind, for the dropzone's own obviously-
// wrong-file check -- not exhaustive magic-byte detection (that's the
// gatekeeper's job), just a quick accept/reject signal for the UI.
export const ACCEPTED_EXTENSIONS = [
  ".pdf",
  ".png",
  ".jpg",
  ".jpeg",
  ".tif",
  ".tiff",
  ".xlsx",
  ".xls",
  ".csv",
];

// Mirrors backend/app/services/search_svc.py's SEARCH_MODES tuple exactly.
export const SEARCH_MODES = ["hybrid", "keyword", "semantic"] as const;
export type SearchMode = (typeof SEARCH_MODES)[number];

// Shared severity-badge convention -- originally local to M12's
// ValidationBadgeList, promoted here so M13's cross-verify discrepancy
// table (same INFO/WARNING/ERROR/CRITICAL severities) renders identically
// rather than duplicating the mapping.
export type Severity = "INFO" | "WARNING" | "ERROR" | "CRITICAL";
export const SEVERITY_BADGE_VARIANT: Record<
  Severity,
  "default" | "secondary" | "destructive" | "outline"
> = {
  INFO: "secondary",
  WARNING: "outline",
  ERROR: "destructive",
  CRITICAL: "destructive",
};
