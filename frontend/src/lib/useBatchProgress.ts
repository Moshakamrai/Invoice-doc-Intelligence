"use client";

/**
 * Wraps EventSource against /api/batches/{batchId}/stream (SPEC §12).
 * Redis hash values always come back as strings (confirmed live against
 * a real event: {"document_id":"...","pct":"100",...}) -- every numeric
 * field is parsed explicitly, never trusted as already-numeric JSON.
 */

import { useEffect, useRef, useState } from "react";
import { TERMINAL_STATUSES, type DocumentStatus, type PipelineStage } from "./constants";

export interface ProgressSnapshot {
  document_id: string;
  status: DocumentStatus;
  stage: PipelineStage;
  processed_pages: number;
  total_pages: number;
  failed_pages: number;
  pct: number;
  message: string;
  updated_at: string;
}

interface RawProgressPayload {
  document_id?: string;
  status?: string;
  stage?: string;
  processed_pages?: string;
  total_pages?: string;
  failed_pages?: string;
  pct?: string;
  message?: string;
  updated_at?: string;
}

function parseSnapshot(raw: RawProgressPayload): ProgressSnapshot | null {
  if (!raw.document_id || !raw.status || !raw.stage) return null;
  return {
    document_id: raw.document_id,
    status: raw.status as DocumentStatus,
    stage: raw.stage as PipelineStage,
    processed_pages: Number(raw.processed_pages ?? 0),
    total_pages: Number(raw.total_pages ?? 0),
    failed_pages: Number(raw.failed_pages ?? 0),
    pct: Number(raw.pct ?? 0),
    message: raw.message ?? "",
    updated_at: raw.updated_at ?? "",
  };
}

export function useBatchProgress(batchId: string | null) {
  const [progressByDocument, setProgressByDocument] = useState<Map<string, ProgressSnapshot>>(
    new Map(),
  );
  const [isConnected, setIsConnected] = useState(false);
  const eventSourceRef = useRef<EventSource | null>(null);

  useEffect(() => {
    if (!batchId) return;

    const eventSource = new EventSource(`/api/batches/${batchId}/stream`);
    eventSourceRef.current = eventSource;

    eventSource.onopen = () => setIsConnected(true);
    eventSource.onerror = () => setIsConnected(false);

    eventSource.addEventListener("progress", (event: MessageEvent<string>) => {
      let raw: RawProgressPayload;
      try {
        raw = JSON.parse(event.data);
      } catch {
        return;
      }
      const snapshot = parseSnapshot(raw);
      if (!snapshot) return;

      setProgressByDocument((prev) => {
        const next = new Map(prev);
        next.set(snapshot.document_id, snapshot);
        return next;
      });
    });

    return () => {
      eventSource.close();
      eventSourceRef.current = null;
      setIsConnected(false);
    };
  }, [batchId]);

  // Closes the connection once every known document in the batch has
  // reached a terminal status -- nothing left to stream, no point
  // holding the connection open (SPEC §12's own backend SSE endpoint
  // already closes server-side on a per-document terminal status; this
  // mirrors that on the client for the aggregate batch view).
  useEffect(() => {
    if (progressByDocument.size === 0) return;
    const allTerminal = Array.from(progressByDocument.values()).every((snapshot) =>
      TERMINAL_STATUSES.includes(snapshot.status),
    );
    if (allTerminal && eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
      setIsConnected(false);
    }
  }, [progressByDocument]);

  return { progressByDocument, isConnected };
}
