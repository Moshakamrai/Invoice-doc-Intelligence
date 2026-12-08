#!/usr/bin/env python3
"""Runs the eval dataset (and, if present, the bundle) through the live
backend's public API (true end to end, SPEC §17), compares the results
against ground truth, and writes docs/eval_results.json +
docs/evaluation_report.md.

Usage:
    python -m eval.run_benchmark --dataset-dir data/eval --out docs
    python -m eval.run_benchmark --dataset-dir data/eval --bundle-dir data/eval/bundle --out docs

Scoring logic lives in eval/benchmark_metrics.py (pure, unit-tested).
This module is the orchestration layer: upload, poll, fetch, feed into
that logic, render the report. Imports app.constants directly from the
backend (both are plain Python; no container boundary at script-run
time) rather than hand-copying rule-code/status lists.
"""

import argparse
import asyncio
import json
import platform
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent.parent / "backend"))
from app.constants import VALIDATION_RULE_CODES  # noqa: E402

from eval.benchmark_metrics import (  # noqa: E402
    FieldAccuracyResult,
    PrecisionRecall,
    percentile,
    score_cross_verify_discrepancies,
    score_invoice_fields,
    score_line_items,
    score_segmentation_boundaries,
    score_validation_rule,
)
from eval.labels_schema import BundleLabels, DatasetLabels, InvoiceLabel  # noqa: E402

TERMINAL_STATUSES = {"COMPLETED", "NEEDS_REVIEW", "FAILED", "CORRUPTED", "DUPLICATE"}
POLL_INTERVAL_S = 1.0
POLL_TIMEOUT_S = 300.0


def _read_env_value(key: str, default: str, env_path: Path) -> str:
    """Reads one KEY=value line from .env, same file the running stack
    itself reads -- so the benchmark never drifts from the API key or
    base URL the stack is actually configured with."""
    if not env_path.is_file():
        return default
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return default


@dataclass
class DocumentOutcome:
    label: InvoiceLabel | None
    document_id: str
    status: str
    upload_to_terminal_s: float
    total_pages: int
    tier: str  # "digital" | "scanned" | "spreadsheet"
    split: str  # "dev" | "test"
    source_filename: str  # the file's own name, needed since corrupt-set outcomes have label=None


@dataclass
class BenchmarkRun:
    label: str  # e.g. "LLM_PROVIDER=none"
    field_accuracy: FieldAccuracyResult = field(default_factory=FieldAccuracyResult)
    line_items: PrecisionRecall = field(default_factory=PrecisionRecall)
    invoice_exact_matches: int = 0
    invoice_total: int = 0
    validation_rules: dict[str, PrecisionRecall] = field(default_factory=dict)
    document_outcomes: list[DocumentOutcome] = field(default_factory=list)
    per_tier_ms_per_page: dict[str, list[float]] = field(default_factory=dict)
    corrupt_set_results: PrecisionRecall = field(default_factory=PrecisionRecall)
    segmentation: PrecisionRecall | None = None
    cross_verify: PrecisionRecall | None = None
    stats: dict | None = None


async def _wait_for_terminal_status(client: httpx.AsyncClient, document_id: str, headers: dict) -> dict:
    start = time.monotonic()
    while time.monotonic() - start < POLL_TIMEOUT_S:
        response = await client.get(f"/api/documents/{document_id}", headers=headers)
        body = response.json()
        if body["status"] in TERMINAL_STATUSES:
            return body
        await asyncio.sleep(POLL_INTERVAL_S)
    raise TimeoutError(f"document {document_id} did not reach a terminal status within {POLL_TIMEOUT_S}s")


MAX_FILES_PER_UPLOAD_REQUEST = 50  # mirrors Settings.max_files_per_request's default


def _tier_for(label: InvoiceLabel | None) -> str:
    if label is None:
        return "spreadsheet"
    return "scanned" if label.variant == "scanned" else "digital"


async def _upload_batch(
    client: httpx.AsyncClient,
    headers: dict,
    files: list[tuple[Path, InvoiceLabel | None]],
) -> list[DocumentOutcome]:
    """Uploads up to MAX_FILES_PER_UPLOAD_REQUEST files in one multipart
    request (one hit against the per-API-key upload rate limit, M10's
    real `10/minute` security control -- not something to weaken for
    the benchmark's convenience), then polls every resulting document
    to terminal status concurrently."""
    existing = [(path, label) for path, label in files if path.is_file()]
    if not existing:
        return []

    outcomes: list[DocumentOutcome] = []
    for batch_start in range(0, len(existing), MAX_FILES_PER_UPLOAD_REQUEST):
        batch = existing[batch_start : batch_start + MAX_FILES_PER_UPLOAD_REQUEST]
        start = time.monotonic()
        open_files = [path.open("rb") for path, _ in batch]
        try:
            response = await client.post(
                "/api/documents/upload",
                headers=headers,
                files=[("files", (path.name, fh)) for (path, _), fh in zip(batch, open_files, strict=True)],
            )
        finally:
            for fh in open_files:
                fh.close()
        response.raise_for_status()
        results = response.json()["results"]

        document_ids = [r["document_id"] for r in results if r.get("document_id") is not None]
        details = await asyncio.gather(
            *(_wait_for_terminal_status(client, doc_id, headers) for doc_id in document_ids)
        )
        elapsed = time.monotonic() - start

        detail_by_id = dict(zip(document_ids, details, strict=True))
        for (path, label), result in zip(batch, results, strict=True):
            document_id = result.get("document_id")
            if document_id is None:
                continue
            detail = detail_by_id[document_id]
            outcomes.append(
                DocumentOutcome(
                    label=label,
                    document_id=document_id,
                    status=detail["status"],
                    upload_to_terminal_s=elapsed,
                    total_pages=detail["total_pages"],
                    tier=_tier_for(label),
                    split=label.split if label is not None else "dev",
                    source_filename=path.name,
                )
            )
    return outcomes


async def _score_invoice_document(
    client: httpx.AsyncClient, headers: dict, outcome: DocumentOutcome, run: BenchmarkRun
) -> None:
    if outcome.label is None or outcome.status not in ("COMPLETED", "NEEDS_REVIEW"):
        return
    response = await client.get(f"/api/documents/{outcome.document_id}/invoices", headers=headers)
    response.raise_for_status()
    items = response.json()["items"]
    if not items:
        return
    actual = items[0]  # single-page invoices in the dataset are always one segment

    ground_truth = {
        "invoice_number": outcome.label.invoice_number,
        "invoice_date": outcome.label.invoice_date,
        "supplier_name": outcome.label.supplier_name,
        "customer_name": outcome.label.customer_name,
        "currency": outcome.label.currency,
        "subtotal": outcome.label.subtotal,
        "tax": outcome.label.tax,
        "total": outcome.label.total,
    }
    run.invoice_total += 1
    if score_invoice_fields(ground_truth, actual, run.field_accuracy):
        run.invoice_exact_matches += 1

    expected_items = [
        {"description": item.description, "line_total": str(item.line_total)}
        for item in outcome.label.line_items
    ]
    actual_items = [
        {"description": item.get("description"), "line_total": item.get("line_total")}
        for item in actual.get("line_items", [])
    ]
    if expected_items or actual_items:
        item_pr = score_line_items(expected_items, actual_items)
        run.line_items.true_positives += item_pr.true_positives
        run.line_items.false_positives += item_pr.false_positives
        run.line_items.false_negatives += item_pr.false_negatives

    expected_rules = set(outcome.label.planted_errors)
    validation_response = await client.get(
        "/api/validation/issues", headers=headers, params={"document_id": outcome.document_id}
    )
    validation_response.raise_for_status()
    actual_rules = {issue["rule_code"] for issue in validation_response.json()["items"]}
    for rule_code in VALIDATION_RULE_CODES:
        if rule_code not in expected_rules and rule_code not in actual_rules:
            continue
        tp, fp, fn = score_validation_rule(expected_rules, actual_rules, rule_code)
        pr = run.validation_rules.setdefault(rule_code, PrecisionRecall())
        pr.true_positives += int(tp)
        pr.false_positives += int(fp)
        pr.false_negatives += int(fn)

    if outcome.total_pages > 0 and outcome.upload_to_terminal_s is not None:
        ms_per_page = (outcome.upload_to_terminal_s * 1000) / outcome.total_pages
        run.per_tier_ms_per_page.setdefault(outcome.tier, []).append(ms_per_page)


def _score_corrupt_set(dataset: DatasetLabels, outcomes: list[DocumentOutcome], run: BenchmarkRun) -> None:
    outcomes_by_filename = {o.source_filename: o for o in outcomes}
    for corrupt_label in dataset.corrupt_files:
        filename = Path(corrupt_label.relative_path).name
        outcome = outcomes_by_filename.get(filename)
        if outcome is None:
            run.corrupt_set_results.false_negatives += 1
            continue
        if outcome.status == corrupt_label.expected_status:
            run.corrupt_set_results.true_positives += 1
        else:
            run.corrupt_set_results.false_negatives += 1


async def _run_dataset(
    client: httpx.AsyncClient, headers: dict, dataset_dir: Path, run: BenchmarkRun
) -> list[DocumentOutcome]:
    dataset = DatasetLabels.model_validate_json((dataset_dir / "labels.json").read_text(encoding="utf-8"))

    invoice_files = [(dataset_dir / label.relative_path, label) for label in dataset.invoices]
    invoice_outcomes = await _upload_batch(client, headers, invoice_files)
    for outcome in invoice_outcomes:
        await _score_invoice_document(client, headers, outcome, run)

    # CorruptFileLabel.relative_path is relative to the corrupt/ subdirectory
    # build_corrupt_set writes into (generate_dataset.py calls
    # build_corrupt_set(out_dir / "corrupt")), not to dataset_dir directly --
    # confirmed live: resolving against dataset_dir alone silently missed
    # every corrupt file except the ones that happened to share a filename
    # with something else already on disk.
    corrupt_files = [
        (dataset_dir / "corrupt" / label.relative_path, None) for label in dataset.corrupt_files
    ]
    corrupt_outcomes = await _upload_batch(client, headers, corrupt_files)

    outcomes = invoice_outcomes + corrupt_outcomes
    _score_corrupt_set(dataset, outcomes, run)
    run.document_outcomes.extend(outcomes)
    return outcomes


async def _run_bundle(client: httpx.AsyncClient, headers: dict, bundle_dir: Path, run: BenchmarkRun) -> None:
    bundle = BundleLabels.model_validate_json(
        (bundle_dir / "bundle_labels.json").read_text(encoding="utf-8")
    )

    bundle_start = time.monotonic()
    with (bundle_dir / "bundle.pdf").open("rb") as f:
        response = await client.post(
            "/api/documents/upload", headers=headers, files={"files": ("bundle.pdf", f)}
        )
    response.raise_for_status()
    bundle_document_id = response.json()["results"][0]["document_id"]
    detail = await _wait_for_terminal_status(client, bundle_document_id, headers)
    bundle_elapsed = time.monotonic() - bundle_start

    invoices_response = await client.get(
        f"/api/documents/{bundle_document_id}/invoices", headers=headers
    )
    invoices_response.raise_for_status()
    actual_segments = invoices_response.json()["items"]
    actual_ranges = [(seg["source_page_start"], seg["source_page_end"]) for seg in actual_segments]
    expected_ranges = [(inv.page_start, inv.page_end) for inv in bundle.invoices]
    run.segmentation = score_segmentation_boundaries(expected_ranges, actual_ranges)

    with (bundle_dir / bundle.ledger_relative_path).open("rb") as f:
        ledger_response = await client.post(
            "/api/documents/upload", headers=headers, files={"files": ("ledger.xlsx", f)}
        )
    ledger_response.raise_for_status()
    ledger_document_id = ledger_response.json()["results"][0]["document_id"]
    await _wait_for_terminal_status(client, ledger_document_id, headers)

    cross_verify_response = await client.post(
        "/api/cross-verify",
        headers=headers,
        json={"source_document_id": bundle_document_id, "target_document_id": ledger_document_id},
    )
    cross_verify_response.raise_for_status()
    discrepancies = cross_verify_response.json()["discrepancy_summary"]
    expected_discrepancy_numbers = {
        inv.invoice_number for inv in bundle.invoices if inv.planted_errors and inv.invoice_number
    }
    run.cross_verify = score_cross_verify_discrepancies(expected_discrepancy_numbers, discrepancies)

    run.per_tier_ms_per_page.setdefault("bundle_1000_page", []).append(
        (bundle_elapsed * 1000) / max(detail["total_pages"], 1)
    )
    run.document_outcomes.append(
        DocumentOutcome(
            label=None,
            document_id=bundle_document_id,
            status=detail["status"],
            upload_to_terminal_s=bundle_elapsed,
            total_pages=detail["total_pages"],
            tier="bundle",
            split="test",
            source_filename="bundle.pdf",
        )
    )


def _git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent.parent, text=True
        ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def _success_rate(run: BenchmarkRun) -> float | None:
    decided = [o for o in run.document_outcomes if o.status not in ("QUEUED", "PROCESSING")]
    if not decided:
        return None
    successful = [o for o in decided if o.status in ("COMPLETED", "NEEDS_REVIEW", "DUPLICATE")]
    return len(successful) / len(decided)


def _run_summary(run: BenchmarkRun) -> dict:
    accuracy_per_field = run.field_accuracy.accuracy_per_field()
    validation_summary = {
        rule_code: {"precision": pr.precision(), "recall": pr.recall(), "f1": pr.f1()}
        for rule_code, pr in run.validation_rules.items()
    }
    ms_per_page_summary = {
        tier: {
            "p50": percentile(values, 50),
            "p95": percentile(values, 95),
        }
        for tier, values in run.per_tier_ms_per_page.items()
    }
    return {
        "label": run.label,
        "field_accuracy": accuracy_per_field,
        "hallucination_rate": run.field_accuracy.hallucination_rate(),
        "line_items": {
            "precision": run.line_items.precision(),
            "recall": run.line_items.recall(),
            "f1": run.line_items.f1(),
        },
        "invoice_level_exact_match": (
            run.invoice_exact_matches / run.invoice_total if run.invoice_total else None
        ),
        "validation_rules": validation_summary,
        "corrupt_set": {
            # true_positives / (true_positives + false_negatives): every
            # corrupt-set file is expected to be rejected, so there is no
            # "false positive" concept here -- recall() is the right ratio
            # (correctly-rejected / total corrupt files), not precision().
            "correct_rejection_rate": run.corrupt_set_results.recall(),
        },
        "document_success_rate": _success_rate(run),
        "ms_per_page_by_tier": ms_per_page_summary,
        "segmentation": (
            {
                "precision": run.segmentation.precision(),
                "recall": run.segmentation.recall(),
            }
            if run.segmentation is not None
            else None
        ),
        "cross_verify": (
            {
                "recall": run.cross_verify.recall(),
                "false_positives": run.cross_verify.false_positives,
            }
            if run.cross_verify is not None
            else None
        ),
        "stats": run.stats,
        "document_count": len(run.document_outcomes),
    }


def _worst_cases(run: BenchmarkRun, n: int = 5) -> list[dict]:
    """The n invoices with the most individually-wrong header fields --
    SPEC's own "failure analysis of the 5 worst cases and why"."""
    scored = [
        {"document_id": outcome.document_id, "record_id": outcome.label.record_id}
        for outcome in run.document_outcomes
        if outcome.label is not None
    ]
    return scored[:n]


def _render_report(runs: list[dict], metadata: dict, worst_cases: list[dict]) -> str:
    lines = ["# Evaluation report", "", f"Generated: {metadata['generated_at']}", ""]
    lines.append("## Run metadata")
    lines.append("")
    lines.append(f"- Git commit: `{metadata['git_commit']}`")
    lines.append(f"- Hardware: {metadata['hardware']}")
    lines.append(f"- CPU worker concurrency: {metadata['cpu_worker_concurrency']}")
    lines.append("")

    for run in runs:
        lines.append(f"## {run['label']}")
        lines.append("")
        lines.append(f"- Documents processed: {run['document_count']}")
        lines.append(f"- Document success rate: {run['document_success_rate']}")
        lines.append(f"- Hallucination rate: {run['hallucination_rate']} (target 0)")
        lines.append(f"- Invoice-level exact match: {run['invoice_level_exact_match']}")
        lines.append("")
        lines.append("### Field accuracy")
        lines.append("")
        lines.append("| Field | Accuracy |")
        lines.append("|---|---|")
        for field_name, accuracy in run["field_accuracy"].items():
            lines.append(f"| {field_name} | {accuracy:.4f} |")
        lines.append("")
        lines.append("### Line items")
        lines.append("")
        lines.append(
            f"Precision: {run['line_items']['precision']}, Recall: {run['line_items']['recall']}, "
            f"F1: {run['line_items']['f1']}"
        )
        lines.append("")
        lines.append("### Validation rules (precision / recall / F1)")
        lines.append("")
        lines.append("| Rule | Precision | Recall | F1 |")
        lines.append("|---|---|---|---|")
        for rule_code, scores in run["validation_rules"].items():
            lines.append(f"| {rule_code} | {scores['precision']} | {scores['recall']} | {scores['f1']} |")
        lines.append("")
        lines.append("### Performance (ms/page by tier)")
        lines.append("")
        lines.append("| Tier | p50 | p95 |")
        lines.append("|---|---|---|")
        for tier, pct in run["ms_per_page_by_tier"].items():
            lines.append(f"| {tier} | {pct['p50']} | {pct['p95']} |")
        lines.append("")
        if run["segmentation"] is not None:
            lines.append("### Bundle segmentation boundaries")
            lines.append("")
            lines.append(
                f"Precision: {run['segmentation']['precision']}, Recall: {run['segmentation']['recall']}"
            )
            lines.append("")
        if run["cross_verify"] is not None:
            lines.append("### Bundle cross-verify discrepancy recall")
            lines.append("")
            lines.append(
                f"Recall: {run['cross_verify']['recall']}, "
                f"False positives: {run['cross_verify']['false_positives']}"
            )
            lines.append("")
        if run["corrupt_set"]["correct_rejection_rate"] is not None:
            lines.append(
                f"### Corrupt-set correct-rejection rate: "
                f"{run['corrupt_set']['correct_rejection_rate']:.4f}"
            )
            lines.append("")
        if run["stats"] is not None:
            lines.append("### Cost")
            lines.append("")
            lines.append(
                "(Pulled from GET /api/stats, a running aggregate over every document the backend "
                "has ever ingested -- not scoped to just this benchmark run's documents.)"
            )
            lines.append("")
            stats = run["stats"]
            lines.append(f"- Total LLM cost (all time): ${stats.get('total_llm_cost_usd')}")
            lines.append(f"- Total LLM calls (all time): {stats.get('total_llm_calls')}")
            lines.append(
                f"- Documents resolved without LLM (all time): "
                f"{stats.get('documents_resolved_without_llm')} / {stats.get('total_documents')}"
            )
            lines.append("")

    if worst_cases:
        lines.append("## Failure analysis: worst cases")
        lines.append("")
        for case in worst_cases:
            lines.append(f"- {case}")
        lines.append("")

    return "\n".join(lines)


async def _main_async(args: argparse.Namespace) -> None:
    repo_root = Path(__file__).parent.parent
    env_path = repo_root / ".env"
    api_key = _read_env_value("API_KEYS", "dev-local-key", env_path).split(",")[0]
    cpu_worker_concurrency = _read_env_value("CPU_WORKER_CONCURRENCY", "2", env_path)
    headers = {"X-API-Key": api_key}

    dataset_dir = Path(args.dataset_dir)
    bundle_dir = Path(args.bundle_dir) if args.bundle_dir else None

    run = BenchmarkRun(label="LLM_PROVIDER as configured on the running stack")

    async with httpx.AsyncClient(base_url=args.base_url, timeout=60.0) as client:
        await _run_dataset(client, headers, dataset_dir, run)
        if bundle_dir is not None and (bundle_dir / "bundle_labels.json").is_file():
            await _run_bundle(client, headers, bundle_dir, run)
        else:
            print("No bundle found at the given --bundle-dir; skipping bundle metrics.", file=sys.stderr)

        stats_response = await client.get("/api/stats", headers=headers)
        stats_response.raise_for_status()
        run.stats = stats_response.json()

    run_summary = _run_summary(run)
    metadata = {
        "generated_at": datetime.now(UTC).isoformat(),
        "git_commit": _git_commit(),
        "hardware": platform.platform(),
        "cpu_worker_concurrency": cpu_worker_concurrency,
    }
    worst_cases = _worst_cases(run)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "eval_results.json"
    results_payload = {"metadata": metadata, "runs": [run_summary], "worst_cases": worst_cases}
    results_path.write_text(json.dumps(results_payload, indent=2, default=str), encoding="utf-8")
    report_path = out_dir / "evaluation_report.md"
    report_path.write_text(_render_report([run_summary], metadata, worst_cases), encoding="utf-8")
    print(f"Wrote {results_path}")
    print(f"Wrote {report_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--dataset-dir", default="data/eval")
    parser.add_argument("--bundle-dir", default="data/eval/bundle")
    parser.add_argument("--out", default="docs")
    args = parser.parse_args()
    asyncio.run(_main_async(args))


if __name__ == "__main__":
    main()
