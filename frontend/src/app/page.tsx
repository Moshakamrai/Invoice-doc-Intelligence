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
      <header className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold">Document Intelligence System</h1>
          <p className="text-sm text-muted-foreground">
            Upload invoices for AI-powered extraction and validation.
          </p>
        </div>
        <nav className="flex gap-4 text-sm">
          <Link href="/cross-verify" className="underline">
            Cross-verify
          </Link>
          <Link href="/search" className="underline">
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

      <section>
        <h2 className="mb-3 text-lg font-medium">Queue</h2>
        <LiveQueueTable progressByDocument={progressByDocument} refreshKey={refreshKey} />
      </section>

      <section>
        <h2 className="mb-3 text-lg font-medium">Needs review</h2>
        <ReviewQueue refreshKey={refreshKey} />
      </section>
    </main>
  );
}
