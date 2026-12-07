"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { DocumentBBoxViewer } from "@/components/DocumentBBoxViewer";
import { InvoiceEditorForm } from "@/components/InvoiceEditorForm";
import { ValidationBadgeList } from "@/components/ValidationBadgeList";
import { AuditHistoryTab } from "@/components/AuditHistoryTab";
import { getDocument, getDocumentInvoices, type DocumentDetail, type InvoiceDetail } from "@/lib/api";

export default function DocumentInspectorPage() {
  const params = useParams<{ id: string }>();
  const documentId = params.id;
  const searchParams = useSearchParams();
  // M13 D2: a link from /search or /cross-verify can open this page on a
  // specific page via ?page=N -- falls back to the viewer's own default
  // (page 1) when absent or not a valid positive integer.
  const pageParam = Number(searchParams.get("page"));
  const initialPage = Number.isInteger(pageParam) && pageParam > 0 ? pageParam : undefined;

  const [documentDetail, setDocument] = useState<DocumentDetail | null>(null);
  const [invoices, setInvoices] = useState<InvoiceDetail[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activeInvoiceIndex, setActiveInvoiceIndex] = useState(0);
  const [focusedFieldName, setFocusedFieldName] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    Promise.all([getDocument(documentId), getDocumentInvoices(documentId)])
      .then(([doc, invoiceList]) => {
        if (cancelled) return;
        setDocument(doc);
        setInvoices(invoiceList.items);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load document");
      });
    return () => {
      cancelled = true;
    };
  }, [documentId, refreshKey]);

  function handleSaved() {
    setRefreshKey((k) => k + 1);
  }

  if (error) {
    return (
      <main className="mx-auto max-w-6xl p-8">
        <p className="text-sm text-destructive">Could not load document: {error}</p>
        <Link href="/" className="text-sm underline">
          Back to dashboard
        </Link>
      </main>
    );
  }

  if (!documentDetail || !invoices) {
    return (
      <main className="mx-auto max-w-6xl p-8">
        <p className="text-sm text-muted-foreground">Loading document…</p>
      </main>
    );
  }

  const activeInvoice = invoices[activeInvoiceIndex] ?? null;

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-6 p-8">
      <header className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold">{documentDetail.filename}</h1>
          <p className="text-sm text-muted-foreground">
            {documentDetail.file_kind} · {documentDetail.status} · {documentDetail.total_pages} page(s)
          </p>
        </div>
        <Link href="/" className="text-sm underline">
          Back to dashboard
        </Link>
      </header>

      {invoices.length === 0 ? (
        <p className="text-sm text-muted-foreground">No invoices extracted from this document.</p>
      ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <section>
            <DocumentBBoxViewer
              documentId={documentId}
              fileKind={documentDetail.file_kind}
              totalPages={documentDetail.total_pages}
              invoice={activeInvoice}
              focusedFieldName={focusedFieldName}
              onFocusField={setFocusedFieldName}
              initialPage={initialPage}
            />
          </section>

          <section>
            <Tabs defaultValue="edit">
              <TabsList>
                <TabsTrigger value="edit">Edit</TabsTrigger>
                <TabsTrigger value="audit">Audit history</TabsTrigger>
              </TabsList>
              <TabsContent value="edit" className="flex flex-col gap-6">
                <InvoiceEditorForm
                  invoices={invoices}
                  activeInvoiceIndex={activeInvoiceIndex}
                  onSelectInvoice={setActiveInvoiceIndex}
                  focusedFieldName={focusedFieldName}
                  onFocusField={setFocusedFieldName}
                  onSaved={handleSaved}
                />
                <div>
                  <h2 className="mb-2 text-sm font-medium">Validation issues</h2>
                  <ValidationBadgeList
                    documentId={documentId}
                    refreshKey={refreshKey}
                    focusedFieldName={focusedFieldName}
                    onFocusField={setFocusedFieldName}
                  />
                </div>
              </TabsContent>
              <TabsContent value="audit">
                {activeInvoice && <AuditHistoryTab invoiceId={activeInvoice.id} />}
              </TabsContent>
            </Tabs>
          </section>
        </div>
      )}
    </main>
  );
}
