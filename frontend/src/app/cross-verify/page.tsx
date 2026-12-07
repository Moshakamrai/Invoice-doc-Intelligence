"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  getDocumentInvoices,
  listDocuments,
  listCrossVerifyRuns,
  runCrossVerify,
  type CrossVerifyDetail,
  type DocumentListItem,
  type DiscrepancyOut,
} from "@/lib/api";
import { SEVERITY_BADGE_VARIANT } from "@/lib/constants";

// A page number to open each side of a discrepancy at (Decision D1, M13
// plan): discrepancy_summary carries invoice_number but never a page --
// cross_verify.py's own comparison operates on InvoiceSnapshot objects
// that don't carry page info either. Looked up client-side instead, by
// matching invoice_number against each document's own invoice list.
type InvoicePageIndex = Map<string, number>;

function buildInvoicePageIndex(
  invoices: { invoice_number: string | null; source_page_start: number }[],
): InvoicePageIndex {
  const index: InvoicePageIndex = new Map();
  for (const inv of invoices) {
    if (inv.invoice_number) index.set(inv.invoice_number, inv.source_page_start);
  }
  return index;
}

function DocumentPicker({
  documents,
  value,
  onChange,
  label,
}: {
  documents: DocumentListItem[];
  value: string | undefined;
  onChange: (id: string) => void;
  label: string;
}) {
  return (
    <div className="flex flex-col gap-1">
      <label className="text-xs text-muted-foreground">{label}</label>
      <Select value={value} onValueChange={(next) => next && onChange(next)}>
        <SelectTrigger className="w-64">
          <SelectValue placeholder="Select a document" />
        </SelectTrigger>
        <SelectContent>
          {documents.map((doc) => (
            <SelectItem key={doc.id} value={doc.id}>
              {doc.filename}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

function SummaryBar({ run }: { run: CrossVerifyDetail }) {
  const missingCount = run.discrepancy_summary.filter(
    (d) => d.type === "MISSING_IN_TARGET" || d.type === "MISSING_IN_SOURCE",
  ).length;
  return (
    <div className="flex gap-4 rounded border p-4 text-sm">
      <span>
        <strong>{run.matched_count}</strong> matched
      </span>
      <span>
        <strong>{run.discrepancy_count}</strong> discrepancies
      </span>
      <span>
        <strong>{missingCount}</strong> missing
      </span>
      <Badge variant={run.match_status === "MATCHED" ? "default" : "destructive"}>
        {run.match_status}
      </Badge>
    </div>
  );
}

export default function CrossVerifyPage() {
  const [documents, setDocuments] = useState<DocumentListItem[]>([]);
  const [sourceId, setSourceId] = useState<string | undefined>();
  const [targetId, setTargetId] = useState<string | undefined>();
  const [activeRun, setActiveRun] = useState<CrossVerifyDetail | null>(null);
  const [history, setHistory] = useState<CrossVerifyDetail[]>([]);
  const [typeFilter, setTypeFilter] = useState<string>("ALL");
  const [isRunning, setIsRunning] = useState(false);
  const [sourcePageIndex, setSourcePageIndex] = useState<InvoicePageIndex>(new Map());
  const [targetPageIndex, setTargetPageIndex] = useState<InvoicePageIndex>(new Map());

  useEffect(() => {
    listDocuments({ limit: 50 })
      .then((data) => setDocuments(data.items))
      .catch(() => toast.error("Failed to load documents"));
    listCrossVerifyRuns({ limit: 20 })
      .then((data) => setHistory(data.items))
      .catch(() => toast.error("Failed to load cross-verify history"));
  }, []);

  async function loadPageIndexes(run: CrossVerifyDetail) {
    try {
      const [sourceInvoices, targetInvoices] = await Promise.all([
        getDocumentInvoices(run.source_document_id),
        getDocumentInvoices(run.target_document_id),
      ]);
      setSourcePageIndex(buildInvoicePageIndex(sourceInvoices.items));
      setTargetPageIndex(buildInvoicePageIndex(targetInvoices.items));
    } catch {
      // Page-jump links degrade to plain document links (no ?page=) if
      // this fails -- not fatal to viewing the discrepancy table itself.
      setSourcePageIndex(new Map());
      setTargetPageIndex(new Map());
    }
  }

  async function handleRun() {
    if (!sourceId || !targetId) {
      toast.error("Select both a source and target document");
      return;
    }
    if (sourceId === targetId) {
      toast.error("Source and target must be different documents");
      return;
    }
    setIsRunning(true);
    try {
      const run = await runCrossVerify({ source_document_id: sourceId, target_document_id: targetId });
      setActiveRun(run);
      setHistory((prev) => [run, ...prev]);
      await loadPageIndexes(run);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Cross-verify failed");
    } finally {
      setIsRunning(false);
    }
  }

  async function handleSelectHistoryRun(run: CrossVerifyDetail) {
    setActiveRun(run);
    await loadPageIndexes(run);
  }

  const discrepancyTypes = useMemo(() => {
    if (!activeRun) return [];
    return Array.from(new Set(activeRun.discrepancy_summary.map((d) => d.type)));
  }, [activeRun]);

  const filteredDiscrepancies = useMemo(() => {
    if (!activeRun) return [];
    if (typeFilter === "ALL") return activeRun.discrepancy_summary;
    return activeRun.discrepancy_summary.filter((d) => d.type === typeFilter);
  }, [activeRun, typeFilter]);

  function discrepancyLinks(d: DiscrepancyOut, run: CrossVerifyDetail) {
    const sourcePage = d.invoice_number ? sourcePageIndex.get(d.invoice_number) : undefined;
    const targetPage = d.invoice_number ? targetPageIndex.get(d.invoice_number) : undefined;
    return (
      <div className="flex gap-2 text-xs">
        {sourcePage && (
          <Link
            href={`/documents/${run.source_document_id}?page=${sourcePage}`}
            className="underline"
          >
            source p.{sourcePage}
          </Link>
        )}
        {targetPage && (
          <Link
            href={`/documents/${run.target_document_id}?page=${targetPage}`}
            className="underline"
          >
            target p.{targetPage}
          </Link>
        )}
      </div>
    );
  }

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-6 p-8">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Cross-verify</h1>
        <Link href="/" className="text-sm underline">
          Back to dashboard
        </Link>
      </header>

      <div className="flex items-end gap-4">
        <DocumentPicker documents={documents} value={sourceId} onChange={setSourceId} label="Source" />
        <DocumentPicker documents={documents} value={targetId} onChange={setTargetId} label="Target" />
        <Button onClick={() => void handleRun()} disabled={isRunning}>
          {isRunning ? "Running…" : "Run"}
        </Button>
      </div>

      {activeRun && (
        <div className="flex flex-col gap-4">
          <SummaryBar run={activeRun} />

          <div className="flex items-center gap-2">
            <span className="text-sm text-muted-foreground">Filter by type:</span>
            <Select value={typeFilter} onValueChange={(next) => next && setTypeFilter(next)}>
              <SelectTrigger className="w-56">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="ALL">All types</SelectItem>
                {discrepancyTypes.map((type) => (
                  <SelectItem key={type} value={type}>
                    {type}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {filteredDiscrepancies.length === 0 ? (
            <p className="text-sm text-muted-foreground">No discrepancies of this type.</p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Invoice</TableHead>
                  <TableHead>Type</TableHead>
                  <TableHead>Field</TableHead>
                  <TableHead>Source</TableHead>
                  <TableHead>Target</TableHead>
                  <TableHead>Diff</TableHead>
                  <TableHead>Severity</TableHead>
                  <TableHead>Open</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredDiscrepancies.map((d, i) => (
                  <TableRow key={i}>
                    <TableCell>{d.invoice_number ?? "—"}</TableCell>
                    <TableCell className="text-xs">{d.type}</TableCell>
                    <TableCell className="text-xs">{d.field ?? "—"}</TableCell>
                    <TableCell className="text-xs">{d.source_value ?? "—"}</TableCell>
                    <TableCell className="text-xs">{d.target_value ?? "—"}</TableCell>
                    <TableCell
                      className={`text-xs ${
                        d.diff && Number(d.diff) !== 0 ? "font-medium text-destructive" : ""
                      }`}
                    >
                      {d.diff ?? "—"}
                    </TableCell>
                    <TableCell>
                      <Badge variant={SEVERITY_BADGE_VARIANT[d.severity]}>{d.severity}</Badge>
                    </TableCell>
                    <TableCell>{discrepancyLinks(d, activeRun)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </div>
      )}

      <section>
        <h2 className="mb-2 text-lg font-medium">Run history</h2>
        {history.length === 0 ? (
          <p className="text-sm text-muted-foreground">No cross-verify runs yet.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Status</TableHead>
                <TableHead>Matched</TableHead>
                <TableHead>Discrepancies</TableHead>
                <TableHead>Run at</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {history.map((run) => (
                <TableRow
                  key={run.id}
                  className="cursor-pointer"
                  onClick={() => void handleSelectHistoryRun(run)}
                >
                  <TableCell>
                    <Badge variant={run.match_status === "MATCHED" ? "default" : "destructive"}>
                      {run.match_status}
                    </Badge>
                  </TableCell>
                  <TableCell>{run.matched_count}</TableCell>
                  <TableCell>{run.discrepancy_count}</TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    {new Date(run.created_at).toLocaleString()}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </section>
    </main>
  );
}
