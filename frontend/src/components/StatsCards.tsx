"use client";

import { useEffect, useState } from "react";
import { FileText, CheckCircle2, AlertTriangle, Clock, DollarSign } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { getStats, type StatsResponse } from "@/lib/api";

function formatPercent(value: number | null): string {
  if (value === null) return "—";
  return `${(value * 100).toFixed(1)}%`;
}

function formatMs(value: number | null): string {
  if (value === null) return "—";
  return `${value.toFixed(0)} ms`;
}

function formatUsd(value: string): string {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? `$${parsed.toFixed(4)}` : "—";
}

interface StatCardProps {
  icon: React.ReactNode;
  label: string;
  value: string;
}

function StatCard({ icon, label, value }: StatCardProps) {
  return (
    <Card>
      <CardHeader className="flex items-center justify-between pb-2">
        <CardTitle className="text-sm font-medium text-muted-foreground">{label}</CardTitle>
        {icon}
      </CardHeader>
      <CardContent>
        <p className="text-2xl font-semibold">{value}</p>
      </CardContent>
    </Card>
  );
}

export function StatsCards() {
  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getStats()
      .then((data) => {
        if (!cancelled) setStats(data);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load stats");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (error) {
    return <p className="text-sm text-destructive">Could not load stats: {error}</p>;
  }

  if (!stats) {
    return (
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
        {Array.from({ length: 5 }).map((_, i) => (
          <Card key={i}>
            <CardContent className="py-8">
              <div className="h-6 animate-pulse rounded bg-muted" />
            </CardContent>
          </Card>
        ))}
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
      <StatCard
        icon={<FileText className="size-4 text-muted-foreground" />}
        label="Documents"
        value={String(stats.total_documents)}
      />
      <StatCard
        icon={<CheckCircle2 className="size-4 text-muted-foreground" />}
        label="Success rate"
        value={formatPercent(stats.success_rate)}
      />
      <StatCard
        icon={<AlertTriangle className="size-4 text-muted-foreground" />}
        label="Needs review"
        value={String(stats.needs_review_count)}
      />
      <StatCard
        icon={<Clock className="size-4 text-muted-foreground" />}
        label="Avg ms/page"
        value={formatMs(stats.avg_ms_per_page)}
      />
      <StatCard
        icon={<DollarSign className="size-4 text-muted-foreground" />}
        label="LLM cost"
        value={formatUsd(stats.total_llm_cost_usd)}
      />
    </div>
  );
}
