/**
 * Typed fetch helpers against the Next.js proxy (/api/..., same-origin,
 * no API key needed client-side -- the proxy injects it server-side).
 * Response shapes mirror backend/app/schemas.py's Pydantic models
 * field-for-field, confirmed against real live responses, not guessed:
 * Decimal fields (e.g. total_llm_cost_usd) serialize as strings.
 */

import type { DocumentStatus, FileKind } from "./constants";

export class ApiError extends Error {
  status: number;
  code: string;
  details: Record<string, unknown>;

  constructor(status: number, code: string, message: string, details: Record<string, unknown>) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail ?? {};
    throw new ApiError(
      response.status,
      detail.code ?? "UNKNOWN_ERROR",
      detail.message ?? response.statusText,
      detail.details ?? {},
    );
  }
  return response.json() as Promise<T>;
}

export interface StatsResponse {
  total_documents: number;
  success_rate: number | null;
  needs_review_count: number;
  avg_ms_per_page: number | null;
  total_llm_cost_usd: string;
}

export function getStats(): Promise<StatsResponse> {
  return request<StatsResponse>("/api/stats");
}

export interface DocumentListItem {
  id: string;
  batch_id: string | null;
  filename: string;
  file_kind: FileKind;
  status: DocumentStatus;
  total_pages: number;
  created_at: string;
}

export interface DocumentListResponse {
  items: DocumentListItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface ListDocumentsFilters {
  status?: DocumentStatus;
  batch_id?: string;
  file_kind?: FileKind;
  limit?: number;
  offset?: number;
}

export function listDocuments(filters: ListDocumentsFilters = {}): Promise<DocumentListResponse> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined) params.set(key, String(value));
  }
  const query = params.toString();
  return request<DocumentListResponse>(`/api/documents${query ? `?${query}` : ""}`);
}

export interface DocumentUploadResult {
  document_id: string;
  filename: string;
  status: DocumentStatus;
  duplicate_of: string | null;
  error_reason: string | null;
}

export interface UploadBatchResponse {
  batch_id: string;
  results: DocumentUploadResult[];
}

export function uploadDocuments(files: File[]): Promise<UploadBatchResponse> {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  return request<UploadBatchResponse>("/api/documents/upload", {
    method: "POST",
    body: formData,
  });
}

export interface ReprocessResponse {
  document_id: string;
  mode: "default" | "full";
  attempt_count: number;
  message: string | null;
}

export function reprocessDocument(
  documentId: string,
  options: { full?: boolean } = {},
): Promise<ReprocessResponse> {
  const query = options.full ? "?full=true" : "";
  return request<ReprocessResponse>(`/api/documents/${documentId}/reprocess${query}`, {
    method: "POST",
  });
}

// --- Document detail + pages (M12 inspector) ---------------------------------

export interface DocumentDetail {
  id: string;
  batch_id: string | null;
  filename: string;
  mime_type: string;
  file_kind: FileKind;
  file_size_bytes: number;
  file_hash_sha256: string;
  duplicate_of: string | null;
  status: DocumentStatus;
  pipeline_stage: string | null;
  extraction_tier: string | null;
  total_pages: number;
  processed_pages: number;
  failed_pages: number;
  attempt_count: number;
  estimated_cost_usd: string;
  processing_time_ms: number | null;
  error_reason: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export function getDocument(documentId: string): Promise<DocumentDetail> {
  return request<DocumentDetail>(`/api/documents/${documentId}`);
}

export interface LayoutBlock {
  bbox: [number, number, number, number];
  text: string;
}

export interface DocumentPageDetail {
  page_number: number;
  sheet_name: string | null;
  row_start: number | null;
  row_end: number | null;
  extraction_tier: string | null;
  raw_text: string | null;
  layout_blocks: LayoutBlock[];
  ocr_confidence: number | null;
  deskew_angle: number | null;
  status: string;
  error_reason: string | null;
}

export function getDocumentPage(documentId: string, pageNumber: number): Promise<DocumentPageDetail> {
  return request<DocumentPageDetail>(`/api/documents/${documentId}/pages/${pageNumber}`);
}

export function pageImageUrl(documentId: string, pageNumber: number): string {
  return `/api/documents/${documentId}/pages/${pageNumber}/image`;
}

// --- Invoices + field metadata (M12 inspector) --------------------------------

// PDF/image extraction methods (HEURISTIC/LLM/HYBRID/MANUAL) record a real
// bbox/page/evidence per field. Confirmed live: `proposed` only appears
// when status is "rejected_ungrounded" AND a value was actually proposed --
// never present otherwise, never present at all for an absent field.
export interface FieldMetaPdf {
  bbox: [number, number, number, number] | null;
  page: number | null;
  method: "HEURISTIC" | "LLM" | "HYBRID" | "MANUAL" | null;
  status: "ok" | "rejected_ungrounded";
  confidence: number;
  evidence: string | null;
  proposed?: string;
}

// Spreadsheet extraction (M7) records which source column a field was
// mapped from, not grounding evidence -- a structurally different shape,
// confirmed live against a real spreadsheet invoice. No bbox, no method,
// no confidence, no evidence per field (Decision D1 in the M12 plan).
export interface FieldMetaSpreadsheet {
  mapped_columns: Record<string, string>;
  used_llm_fallback: boolean;
}

export type FieldMeta = FieldMetaPdf | FieldMetaSpreadsheet;

export function isSpreadsheetFieldMeta(meta: FieldMeta): meta is FieldMetaSpreadsheet {
  return "mapped_columns" in meta;
}

export interface LineItemDetail {
  line_order: number;
  description: string | null;
  quantity: string | null;
  unit_price: string | null;
  line_total: string | null;
  source_page: number | null;
  confidence: number | null;
  bbox: [number, number, number, number] | null;
}

export interface InvoiceDetail {
  id: string;
  document_id: string;
  segment_index: number;
  source_page_start: number;
  source_page_end: number;
  source_sheet: string | null;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  currency: string | null;
  subtotal: string | null;
  tax: string | null;
  total: string | null;
  extraction_method: "HEURISTIC" | "LLM" | "HYBRID" | "SPREADSHEET" | "MANUAL" | null;
  overall_confidence: number | null;
  field_metadata: Record<string, FieldMeta>;
  requires_manual_review: boolean;
  is_manually_verified: boolean;
  line_items: LineItemDetail[];
}

export interface InvoiceListResponse {
  items: InvoiceDetail[];
}

export function getDocumentInvoices(documentId: string): Promise<InvoiceListResponse> {
  return request<InvoiceListResponse>(`/api/documents/${documentId}/invoices`);
}

export interface LineItemCorrection {
  line_order: number;
  description?: string | null;
  quantity?: string | null;
  unit_price?: string | null;
  line_total?: string | null;
}

export interface InvoiceCorrection {
  invoice_number?: string | null;
  invoice_date?: string | null;
  supplier_name?: string | null;
  customer_name?: string | null;
  currency?: string | null;
  subtotal?: string | null;
  tax?: string | null;
  total?: string | null;
  line_items?: LineItemCorrection[];
  verify?: boolean;
}

export function correctInvoice(
  invoiceId: string,
  correction: InvoiceCorrection,
): Promise<InvoiceDetail> {
  return request<InvoiceDetail>(`/api/invoices/${invoiceId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(correction),
  });
}

// --- Validation issues (M12 inspector) ----------------------------------------

export interface ValidationIssueOut {
  id: string;
  document_id: string;
  invoice_id: string | null;
  line_item_id: string | null;
  rule_code: string;
  severity: "INFO" | "WARNING" | "ERROR" | "CRITICAL";
  field_name: string | null;
  expected_value: string | null;
  actual_value: string | null;
  message: string;
  is_resolved: boolean;
  resolved_by: string | null;
  resolved_at: string | null;
  resolution_note: string | null;
  created_at: string;
}

export interface ValidationIssueListResponse {
  items: ValidationIssueOut[];
  total: number;
  limit: number;
  offset: number;
}

export function getValidationIssues(filters: {
  document_id?: string;
  invoice_id?: string;
  is_resolved?: boolean;
}): Promise<ValidationIssueListResponse> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined) params.set(key, String(value));
  }
  const query = params.toString();
  return request<ValidationIssueListResponse>(`/api/validation/issues${query ? `?${query}` : ""}`);
}

export function resolveValidationIssue(issueId: string, resolutionNote: string): Promise<ValidationIssueOut> {
  return request<ValidationIssueOut>(`/api/validation/issues/${issueId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ resolution_note: resolutionNote }),
  });
}

// --- Audit history (M12 inspector) --------------------------------------------

export interface AuditLogEntry {
  id: string;
  document_id: string;
  invoice_id: string | null;
  event_type: string;
  actor: string;
  old_values: Record<string, unknown> | null;
  new_values: Record<string, unknown> | null;
  notes: string | null;
  created_at: string;
}

export interface AuditLogResponse {
  items: AuditLogEntry[];
}

export function getInvoiceAudit(invoiceId: string): Promise<AuditLogResponse> {
  return request<AuditLogResponse>(`/api/invoices/${invoiceId}/audit`);
}

// --- Cross-verify (M13) --------------------------------------------------------

export interface CrossVerifyRequest {
  source_document_id: string;
  target_document_id: string;
  date_tolerance_days?: number;
  total_tolerance?: string;
}

export interface DiscrepancyOut {
  invoice_number: string | null;
  type: "VALUE_MISMATCH" | "MISSING_IN_TARGET" | "MISSING_IN_SOURCE" | "MATCHED_BY_FUZZY_KEY";
  field: string | null;
  line_order: number | null;
  source_value: string | null;
  target_value: string | null;
  diff: string | null;
  severity: "INFO" | "WARNING" | "ERROR" | "CRITICAL";
}

export interface CrossVerifyDetail {
  id: string;
  source_document_id: string;
  target_document_id: string;
  match_status: "MATCHED" | "PARTIAL" | "MISMATCH" | "NO_MATCH";
  matched_count: number;
  discrepancy_count: number;
  parameters: Record<string, unknown>;
  discrepancy_summary: DiscrepancyOut[];
  created_at: string;
}

export function runCrossVerify(crossVerifyRequest: CrossVerifyRequest): Promise<CrossVerifyDetail> {
  return request<CrossVerifyDetail>("/api/cross-verify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(crossVerifyRequest),
  });
}

export interface CrossVerifyListResponse {
  items: CrossVerifyDetail[];
  total: number;
  limit: number;
  offset: number;
}

export function listCrossVerifyRuns(filters: {
  document_id?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<CrossVerifyListResponse> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined) params.set(key, String(value));
  }
  const query = params.toString();
  return request<CrossVerifyListResponse>(`/api/cross-verify${query ? `?${query}` : ""}`);
}

export function getCrossVerifyRun(runId: string): Promise<CrossVerifyDetail> {
  return request<CrossVerifyDetail>(`/api/cross-verify/${runId}`);
}

// --- Search (M13) ---------------------------------------------------------------

export interface SearchResultOut {
  document_id: string;
  filename: string;
  file_kind: FileKind;
  page_number: number;
  invoice_id: string | null;
  invoice_number: string | null;
  supplier_name: string | null;
  total: string | null;
  score: number;
  ranks: Record<string, number>;
  snippet: string | null;
}

export interface SearchResponse {
  items: SearchResultOut[];
}

export interface SearchFilters {
  supplier?: string;
  date_from?: string;
  date_to?: string;
  min_total?: string;
  max_total?: string;
  status?: DocumentStatus;
  requires_manual_review?: boolean;
  file_kind?: FileKind;
}

export function search(
  query: string,
  mode: "hybrid" | "keyword" | "semantic",
  filters: SearchFilters = {},
  pagination: { limit?: number; offset?: number } = {},
): Promise<SearchResponse> {
  const params = new URLSearchParams();
  params.set("q", query);
  params.set("mode", mode);
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined) params.set(key, String(value));
  }
  for (const [key, value] of Object.entries(pagination)) {
    if (value !== undefined) params.set(key, String(value));
  }
  return request<SearchResponse>(`/api/search?${params.toString()}`);
}
