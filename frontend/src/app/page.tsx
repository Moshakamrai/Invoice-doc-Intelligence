"use client";

import { useState } from "react";
import Link from "next/link";
import { StatsCards } from "@/components/StatsCards";
import { UploadDropzone } from "@/components/UploadDropzone";
import { LiveQueueTable } from "@/components/LiveQueueTable";
import { ReviewQueue } from "@/components/ReviewQueue";
import { useBatchProgress } from "@/lib/useBatchProgress";

export default function Home() {
  const [activeBatchId, setActiveBatchId] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const { progressByDocument } = useBatchProgress(activeBatchId);

  function handleUploaded(batchId: string) {
    setActiveBatchId(batchId);
    setRefreshKey((k) => k + 1);
  }

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-10 p-8">
      <header className="flex flex-wrap items-center justify-between gap-4 rounded-4xl bg-primary px-6 py-4 text-primary-foreground">
        <div>
          <h1 className="text-2xl font-semibold">Document Intelligence System</h1>
          <p className="text-sm text-primary-foreground/70">
            Upload invoices for AI-powered extraction and validation.
          </p>
        </div>
        <nav className="flex gap-2 rounded-full bg-primary-foreground/10 p-1 text-sm">
          <Link
            href="/cross-verify"
            className="rounded-full px-4 py-2 font-medium transition-colors hover:bg-primary-foreground/15"
          >
            Cross-verify
          </Link>
          <Link
            href="/search"
            className="rounded-full px-4 py-2 font-medium transition-colors hover:bg-primary-foreground/15"
          >
            Search
          </Link>
        </nav>
      </header>

      <section>
        <StatsCards />
      </section>

      <section>
        <h2 className="mb-3 text-lg font-medium">Upload</h2>
        <UploadDropzone onUploaded={handleUploaded} />
      </section>

      <section className="rounded-3xl border border-border bg-card p-6">
        <h2 className="mb-3 text-lg font-medium">Queue</h2>
        <LiveQueueTable progressByDocument={progressByDocument} refreshKey={refreshKey} />
      </section>

      <section className="rounded-3xl border border-secondary/30 bg-card p-6">
        <h2 className="mb-3 text-lg font-medium text-secondary">Needs review</h2>
        <ReviewQueue refreshKey={refreshKey} />
      </section>
    </main>
  );
}
