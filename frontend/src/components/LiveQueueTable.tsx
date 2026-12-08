"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { RotateCcw, Search } from "lucide-react";
import { toast } from "sonner";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import { Button } from "@/components/ui/button";
import { listDocuments, reprocessDocument, ApiError, type DocumentListItem } from "@/lib/api";
import { STATUS_BADGE_VARIANT } from "@/lib/constants";
import type { ProgressSnapshot } from "@/lib/useBatchProgress";

interface LiveQueueTableProps {
  progressByDocument: Map<string, ProgressSnapshot>;
  refreshKey: number;
}

interface Row {
  id: string;
  filename: string;
  file_kind: string;
  status: string;
  stage: string | null;
  pct: number;
}

function rowFromListItem(item: DocumentListItem): Row {
  return {
    id: item.id,
    filename: item.filename,
    file_kind: item.file_kind,
    status: item.status,
    stage: null,
    pct: item.status === "COMPLETED" || item.status === "NEEDS_REVIEW" ? 100 : 0,
  };
}

function applyProgress(row: Row, snapshot: ProgressSnapshot | undefined): Row {
  if (!snapshot) return row;
  return { ...row, status: snapshot.status, stage: snapshot.stage, pct: snapshot.pct };
}

export function LiveQueueTable({ progressByDocument, refreshKey }: LiveQueueTableProps) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retryingId, setRetryingId] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    listDocuments({ limit: 20 })
      .then((data) => {
        if (!cancelled) setRows(data.items.map(rowFromListItem));
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load documents");
      });
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  async function handleRetry(documentId: string) {
    setRetryingId(documentId);
    try {
      await reprocessDocument(documentId);
      toast.success("Reprocessing started");
    } catch (err) {
      const message = err instanceof ApiError ? err.message : "Retry failed";
      toast.error(message);
    } finally {
      setRetryingId(null);
    }
  }

  if (error) {
    return <p className="text-sm text-destructive">Could not load documents: {error}</p>;
  }

  if (!rows) {
    return <p className="text-sm text-muted-foreground">Loading documents…</p>;
  }

  if (rows.length === 0) {
    return <p className="text-sm text-muted-foreground">No documents uploaded yet.</p>;
  }

  const displayRows = rows.map((row) => applyProgress(row, progressByDocument.get(row.id)));

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Filename</TableHead>
          <TableHead>Status</TableHead>
          <TableHead>Stage</TableHead>
          <TableHead>Progress</TableHead>
          <TableHead>Tier</TableHead>
          <TableHead className="text-right">Action</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {displayRows.map((row) => (
          <TableRow key={row.id}>
            <TableCell className="max-w-64 truncate">
              <Link
                href={`/documents/${row.id}`}
                className="underline-offset-2 hover:underline hover:text-primary"
              >
                {row.filename}
              </Link>
            </TableCell>
            <TableCell>
              <Badge variant={STATUS_BADGE_VARIANT[row.status as keyof typeof STATUS_BADGE_VARIANT]}>
                {row.status}
              </Badge>
            </TableCell>
            <TableCell className="text-sm text-muted-foreground">{row.stage ?? "—"}</TableCell>
            <TableCell className="w-32">
              <Progress value={row.pct} />
            </TableCell>
            <TableCell className="text-sm text-muted-foreground">{row.file_kind}</TableCell>
            <TableCell className="text-right">
              {(row.status === "FAILED" || row.status === "CORRUPTED") && (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={retryingId === row.id}
                  onClick={() => void handleRetry(row.id)}
                >
                  <RotateCcw className="size-3.5" />
                  Retry
                </Button>
              )}
              {row.status === "NEEDS_REVIEW" && (
                <Button size="sm" variant="secondary" render={<Link href={`/documents/${row.id}`} />}>
                  <Search className="size-3.5" />
                  Review
                </Button>
              )}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
