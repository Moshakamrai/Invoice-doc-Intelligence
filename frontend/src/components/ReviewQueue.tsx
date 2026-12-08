"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Search } from "lucide-react";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { listDocuments, type DocumentListItem } from "@/lib/api";
import { STATUS_BADGE_VARIANT } from "@/lib/constants";

// A user landing on an empty-looking review panel reads as "this is
// broken," not "there's nothing to review" -- so when fewer than this
// many documents actually need review, the panel backfills with the
// most recently uploaded documents of any status (clearly labeled via
// their own status badge) so there's always something to look at and
// act on. Real NEEDS_REVIEW rows always come first.
const MIN_VISIBLE_ROWS = 5;

interface ReviewRow extends DocumentListItem {
  needsReview: boolean;
}

// Decision D3 (M11 plan): sorted by the list endpoint's own default
// (created_at DESC), not a true "open error count" -- DocumentListItem
// has no open-issue aggregate today. See PROGRESS.md's M11 known
// limitations for the exact fix path (a validation_issues join/count on
// a future DocumentListItem revision).
export function ReviewQueue({ refreshKey }: { refreshKey: number }) {
  const [rows, setRows] = useState<ReviewRow[] | null>(null);
  const [needsReviewTotal, setNeedsReviewTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    async function load() {
      const needsReview = await listDocuments({ status: "NEEDS_REVIEW", limit: 20 });
      if (cancelled) return;
      setNeedsReviewTotal(needsReview.total);

      const needsReviewRows: ReviewRow[] = needsReview.items.map((item) => ({
        ...item,
        needsReview: true,
      }));

      if (needsReviewRows.length >= MIN_VISIBLE_ROWS) {
        setRows(needsReviewRows);
        return;
      }

      // Backfill with the most recent documents of any status so the
      // panel always shows something actionable, never a sparse/empty-
      // looking box -- excluding documents already shown above.
      const recent = await listDocuments({ limit: MIN_VISIBLE_ROWS + needsReviewRows.length });
      if (cancelled) return;
      const alreadyShown = new Set(needsReviewRows.map((r) => r.id));
      const fillerRows: ReviewRow[] = recent.items
        .filter((item) => !alreadyShown.has(item.id))
        .slice(0, MIN_VISIBLE_ROWS - needsReviewRows.length)
        .map((item) => ({ ...item, needsReview: false }));

      setRows([...needsReviewRows, ...fillerRows]);
    }

    load().catch((err: unknown) => {
      if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load review queue");
    });
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  if (error) {
    return <p className="text-sm text-destructive">Could not load review queue: {error}</p>;
  }

  if (!rows) {
    return <p className="text-sm text-muted-foreground">Loading review queue…</p>;
  }

  if (rows.length === 0) {
    return <p className="text-sm text-muted-foreground">No documents uploaded yet.</p>;
  }

  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-muted-foreground">
        {needsReviewTotal > 0
          ? `${needsReviewTotal} document${needsReviewTotal === 1 ? "" : "s"} need${needsReviewTotal === 1 ? "s" : ""} review.`
          : "Nothing needs review right now — showing recent uploads."}
      </p>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Filename</TableHead>
            <TableHead>Status</TableHead>
            <TableHead>Tier</TableHead>
            <TableHead>Pages</TableHead>
            <TableHead>Uploaded</TableHead>
            <TableHead className="text-right">Action</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={row.id}>
              <TableCell>
                <Link href={`/documents/${row.id}`} className="underline-offset-2 hover:underline">
                  {row.filename}
                </Link>
              </TableCell>
              <TableCell>
                <Badge variant={STATUS_BADGE_VARIANT[row.status]}>{row.status}</Badge>
              </TableCell>
              <TableCell className="text-sm text-muted-foreground">{row.file_kind}</TableCell>
              <TableCell className="text-sm text-muted-foreground">{row.total_pages}</TableCell>
              <TableCell className="text-sm text-muted-foreground">
                {new Date(row.created_at).toLocaleString()}
              </TableCell>
              <TableCell className="text-right">
                <Button
                  size="sm"
                  variant={row.needsReview ? "secondary" : "outline"}
                  render={<Link href={`/documents/${row.id}`} />}
                >
                  <Search className="size-3.5" />
                  {row.needsReview ? "Review" : "Open"}
                </Button>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
