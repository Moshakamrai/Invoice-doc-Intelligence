"use client";

import { useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { search, type SearchFilters, type SearchResultOut } from "@/lib/api";
import { DOCUMENT_STATUSES, FILE_KINDS, SEARCH_MODES, type SearchMode } from "@/lib/constants";

// Simple client-side substring wrap, not a real text-search highlighter
// (M13 known limitation) -- Postgres's own ts_rank_cd can match a lexeme
// the literal query string doesn't contain verbatim, which this won't
// catch, but it's a correct highlight for the common literal-match case.
function highlightSnippet(snippet: string, query: string): React.ReactNode {
  if (!query.trim()) return snippet;
  const terms = query.trim().split(/\s+/).filter(Boolean);
  const pattern = new RegExp(`(${terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");
  const parts = snippet.split(pattern);
  return parts.map((part, i) =>
    terms.some((t) => t.toLowerCase() === part.toLowerCase()) ? (
      <mark key={i}>{part}</mark>
    ) : (
      <span key={i}>{part}</span>
    ),
  );
}

export default function SearchPage() {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<SearchMode>("hybrid");
  const [supplier, setSupplier] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [minTotal, setMinTotal] = useState("");
  const [maxTotal, setMaxTotal] = useState("");
  const [status, setStatus] = useState<string>("ANY");
  const [fileKind, setFileKind] = useState<string>("ANY");
  const [requiresManualReview, setRequiresManualReview] = useState(false);
  const [results, setResults] = useState<SearchResultOut[] | null>(null);
  const [isSearching, setIsSearching] = useState(false);
  const [lastQuery, setLastQuery] = useState("");

  async function handleSearch() {
    setIsSearching(true);
    try {
      const filters: SearchFilters = {};
      if (supplier) filters.supplier = supplier;
      if (dateFrom) filters.date_from = dateFrom;
      if (dateTo) filters.date_to = dateTo;
      if (minTotal) filters.min_total = minTotal;
      if (maxTotal) filters.max_total = maxTotal;
      if (status !== "ANY") filters.status = status as SearchFilters["status"];
      if (fileKind !== "ANY") filters.file_kind = fileKind as SearchFilters["file_kind"];
      if (requiresManualReview) filters.requires_manual_review = true;

      const response = await search(query, mode, filters);
      setResults(response.items);
      setLastQuery(query);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Search failed");
    } finally {
      setIsSearching(false);
    }
  }

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-6 p-8">
      <header className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Search</h1>
        <Link href="/" className="text-sm underline">
          Back to dashboard
        </Link>
      </header>

      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          void handleSearch();
        }}
      >
        <div className="flex gap-2">
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search invoices and document text…"
            className="flex-1"
          />
          <Select value={mode} onValueChange={(next) => next && setMode(next as SearchMode)}>
            <SelectTrigger className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {SEARCH_MODES.map((m) => (
                <SelectItem key={m} value={m}>
                  {m}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button type="submit" disabled={isSearching}>
            {isSearching ? "Searching…" : "Search"}
          </Button>
        </div>

        <div className="flex flex-wrap items-end gap-3 rounded border p-3">
          <div className="flex flex-col gap-1">
            <Label className="text-xs text-muted-foreground">Supplier</Label>
            <Input value={supplier} onChange={(e) => setSupplier(e.target.value)} className="w-40" />
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs text-muted-foreground">Date from</Label>
            <Input
              type="date"
              value={dateFrom}
              onChange={(e) => setDateFrom(e.target.value)}
              className="w-36"
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs text-muted-foreground">Date to</Label>
            <Input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="w-36" />
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs text-muted-foreground">Min total</Label>
            <Input value={minTotal} onChange={(e) => setMinTotal(e.target.value)} className="w-24" />
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs text-muted-foreground">Max total</Label>
            <Input value={maxTotal} onChange={(e) => setMaxTotal(e.target.value)} className="w-24" />
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs text-muted-foreground">Status</Label>
            <Select value={status} onValueChange={(next) => next && setStatus(next)}>
              <SelectTrigger className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="ANY">Any</SelectItem>
                {DOCUMENT_STATUSES.map((s) => (
                  <SelectItem key={s} value={s}>
                    {s}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-1">
            <Label className="text-xs text-muted-foreground">File kind</Label>
            <Select value={fileKind} onValueChange={(next) => next && setFileKind(next)}>
              <SelectTrigger className="w-32">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="ANY">Any</SelectItem>
                {FILE_KINDS.map((k) => (
                  <SelectItem key={k} value={k}>
                    {k}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex items-center gap-2">
            <Checkbox
              id="requires-review"
              checked={requiresManualReview}
              onCheckedChange={(v) => setRequiresManualReview(v === true)}
            />
            <Label htmlFor="requires-review" className="text-sm">
              Needs review only
            </Label>
          </div>
        </div>
      </form>

      {results !== null && (
        <section className="flex flex-col gap-3">
          {results.length === 0 ? (
            <p className="text-sm text-muted-foreground">No results.</p>
          ) : (
            results.map((result, i) => (
              <Link
                key={i}
                href={`/documents/${result.document_id}?page=${result.page_number}`}
                className="flex flex-col gap-1 rounded border p-3 hover:bg-muted/50"
              >
                <div className="flex items-center justify-between">
                  <span className="font-medium">
                    {result.filename} · page {result.page_number}
                  </span>
                  <div className="flex gap-1">
                    {Object.entries(result.ranks).map(([ranker, rank]) => (
                      <Badge key={ranker} variant="secondary">
                        {ranker} #{rank}
                      </Badge>
                    ))}
                  </div>
                </div>
                {result.invoice_number && (
                  <p className="text-xs text-muted-foreground">
                    {result.invoice_number} · {result.supplier_name ?? "—"} · {result.total ?? "—"}
                  </p>
                )}
                {result.snippet && (
                  <p className="text-sm text-muted-foreground">
                    {highlightSnippet(result.snippet, lastQuery)}
                  </p>
                )}
              </Link>
            ))
          )}
        </section>
      )}
    </main>
  );
}
