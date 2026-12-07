"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { listDocuments, type DocumentListItem } from "@/lib/api";

// Decision D3 (M11 plan): sorted by the list endpoint's own default
// (created_at DESC), not a true "open error count" -- DocumentListItem
// has no open-issue aggregate today. See PROGRESS.md's M11 known
// limitations for the exact fix path (a validation_issues join/count on
// a future DocumentListItem revision).
export function ReviewQueue({ refreshKey }: { refreshKey: number }) {
  const [items, setItems] = useState<DocumentListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    listDocuments({ status: "NEEDS_REVIEW", limit: 20 })
      .then((data) => {
        if (!cancelled) setItems(data.items);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load review queue");
      });
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  if (error) {
    return <p className="text-sm text-destructive">Could not load review queue: {error}</p>;
  }

  if (!items) {
    return <p className="text-sm text-muted-foreground">Loading review queue…</p>;
  }

  if (items.length === 0) {
    return <p className="text-sm text-muted-foreground">Nothing needs review right now.</p>;
  }

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Filename</TableHead>
          <TableHead>Tier</TableHead>
          <TableHead>Pages</TableHead>
          <TableHead>Uploaded</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {items.map((item) => (
          <TableRow key={item.id}>
            <TableCell>
              <Link href={`/documents/${item.id}`} className="underline-offset-2 hover:underline">
                {item.filename}
              </Link>
            </TableCell>
            <TableCell className="text-sm text-muted-foreground">{item.file_kind}</TableCell>
            <TableCell className="text-sm text-muted-foreground">{item.total_pages}</TableCell>
            <TableCell className="text-sm text-muted-foreground">
              {new Date(item.created_at).toLocaleString()}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
