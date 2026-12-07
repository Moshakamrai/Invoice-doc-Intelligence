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
