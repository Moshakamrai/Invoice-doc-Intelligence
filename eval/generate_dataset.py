#!/usr/bin/env python3
"""Generates the evaluation dataset: labeled invoices (digital + scanned,
5 templates), multi-format spreadsheets, and a corrupt-file set.

Usage:
    python eval/generate_dataset.py --seed 42 --out data/eval
    python eval/generate_dataset.py --seed 42 --small --out data/eval_small

Ground truth (labels.json) is built and Pydantic-validated before any
file is written, per SPEC §17 ("ground truth first").
"""

import argparse
import random
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from faker import Faker

from eval.bundle import build_bundle
from eval.corrupt_set import build_corrupt_set
from eval.degrade import make_scanned_variant
from eval.invoice_data import GeneratedInvoice, generate_invoice
from eval.labels_schema import DatasetLabels, InvoiceLabel
from eval.render_pdf import PdfRenderer
from eval.spreadsheets import write_ap_ledger_xls, write_ap_ledger_xlsx, write_ledger_csv

DEV_TEMPLATES = ["A", "B", "C"]
TEST_TEMPLATES = ["D", "E"]
SCANNED_FORMATS = ["pdf", "png", "jpg", "tiff"]

EDGE_CASES = [
    "missing_tax",
    "missing_customer",
    "missing_invoice_number",
    "multi_page_line_items",
    "credit_note",
    "eu_number_format",
    "prompt_injection",
]
PLANTED_ERRORS = ["LINE_ITEM_MATH_MISMATCH", "SUBTOTAL_MISMATCH", "TOTAL_MISMATCH"]


@dataclass
class GenerationPlan:
    """How many of what to generate. --small shrinks every count so unit
    tests and quick local runs don't pay for a full Playwright render pass."""

    invoices_per_template: int
    scanned_per_template: int
    edge_cases: list[str]
    planted_errors: list[str]
    include_duplicate: bool
    ledger_invoice_count: int


def _plan(small: bool) -> GenerationPlan:
    if small:
        return GenerationPlan(
            invoices_per_template=1,
            scanned_per_template=1,
            edge_cases=EDGE_CASES[:2],
            planted_errors=PLANTED_ERRORS[:1],
            include_duplicate=True,
            ledger_invoice_count=3,
        )
    return GenerationPlan(
        invoices_per_template=10,
        scanned_per_template=3,
        edge_cases=EDGE_CASES,
        planted_errors=PLANTED_ERRORS,
        include_duplicate=True,
        ledger_invoice_count=8,
    )


def _real_page_count(pdf_path: Path) -> int:
    doc = pymupdf.open(pdf_path)
    try:
        return doc.page_count
    finally:
        doc.close()


def _split_for_template(template_id: str) -> str:
    return "dev" if template_id in DEV_TEMPLATES else "test"


def generate_invoices(
    plan: GenerationPlan, rng: random.Random, faker: Faker, renderer: PdfRenderer, out_dir: Path
) -> list[InvoiceLabel]:
    labels: list[InvoiceLabel] = []
    counter = 0
    all_templates = DEV_TEMPLATES + TEST_TEMPLATES

    def _render_and_label(inv: GeneratedInvoice, template_id: str, split: str) -> InvoiceLabel:
        nonlocal counter
        counter += 1
        pdf_rel = Path("invoices") / "digital" / f"invoice_{counter:04d}.pdf"
        pdf_path = out_dir / pdf_rel
        renderer.render_to_pdf(template_id, inv.rendered_fields, pdf_path)
        inv.label.page_count = _real_page_count(pdf_path)
        inv.label.relative_path = str(pdf_rel)
        return inv.label

    # Plain invoices per template (dev split gets A-C, test split gets D-E).
    for template_id in all_templates:
        split = _split_for_template(template_id)
        for _ in range(plan.invoices_per_template):
            counter_id = f"inv_{len(labels)}"
            inv = generate_invoice(rng, faker, record_id=counter_id, template_id=template_id, split=split)
            labels.append(_render_and_label(inv, template_id, split))

    # Edge cases: one per edge case, rotating through templates.
    for i, edge_case in enumerate(plan.edge_cases):
        template_id = all_templates[i % len(all_templates)]
        split = _split_for_template(template_id)
        inv = generate_invoice(
            rng,
            faker,
            record_id=f"edge_{edge_case}",
            template_id=template_id,
            split=split,
            edge_case=edge_case,
        )
        labels.append(_render_and_label(inv, template_id, split))

    # Planted validation errors: one per rule code.
    for i, planted_error in enumerate(plan.planted_errors):
        template_id = all_templates[i % len(all_templates)]
        split = _split_for_template(template_id)
        inv = generate_invoice(
            rng,
            faker,
            record_id=f"planted_{planted_error}",
            template_id=template_id,
            split=split,
            planted_error=planted_error,
        )
        labels.append(_render_and_label(inv, template_id, split))

    # Duplicate invoice: same invoice_number + supplier, different document.
    if plan.include_duplicate and labels:
        original = next((inv for inv in labels if inv.invoice_number), None)
        if original is not None:
            dup = generate_invoice(
                rng, faker, record_id="dup", template_id="B", split="dev", duplicate_of=original
            )
            labels.append(_render_and_label(dup, "B", "dev"))

    # Scanned variants: take a sample of the already-rendered digital PDFs
    # and degrade them into each output format.
    digital_labels = [label for label in labels if label.variant == "digital"]
    scanned_labels: list[InvoiceLabel] = []
    sample_count = min(plan.scanned_per_template * len(all_templates), len(digital_labels))
    sampled = rng.sample(digital_labels, k=sample_count) if sample_count else []
    for i, source_label in enumerate(sampled):
        source_pdf = out_dir / source_label.relative_path
        file_format = SCANNED_FORMATS[i % len(SCANNED_FORMATS)]
        scan_rel = Path("invoices") / "scanned" / f"scan_{i:04d}.{file_format}"
        scan_path = out_dir / scan_rel
        make_scanned_variant(source_pdf, scan_path, file_format=file_format, seed=rng.randint(0, 2**31))
        scanned_label = source_label.model_copy(
            update={
                "record_id": f"{source_label.record_id}_scanned",
                "variant": "scanned",
                "file_format": file_format,
                "relative_path": str(scan_rel),
            }
        )
        scanned_labels.append(scanned_label)

    return labels + scanned_labels


def generate_dataset(seed: int, small: bool, out_dir: Path) -> DatasetLabels:
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = _plan(small)
    rng = random.Random(seed)
    faker = Faker()
    faker.seed_instance(seed)

    with PdfRenderer() as renderer:
        invoice_labels = generate_invoices(plan, rng, faker, renderer, out_dir)

        ledger_invoices = [
            generate_invoice(rng, faker, record_id=f"ledger_{i}", template_id="A", split="dev")
            for i in range(plan.ledger_invoice_count)
        ]

    spreadsheets_dir = out_dir / "spreadsheets"
    spreadsheet_labels = write_ap_ledger_xlsx(ledger_invoices, spreadsheets_dir / "ledger.xlsx")
    write_ap_ledger_xls(ledger_invoices, spreadsheets_dir / "ledger.xls")
    csv_variants = [
        ("ledger_utf8.csv", "utf-8", ","),
        ("ledger_latin1.csv", "latin-1", ","),
        ("ledger_semicolon.csv", "utf-8", ";"),
    ]
    for filename, encoding, delimiter in csv_variants:
        write_ledger_csv(ledger_invoices, spreadsheets_dir / filename, encoding=encoding, delimiter=delimiter)

    corrupt_labels = build_corrupt_set(out_dir / "corrupt")

    dataset = DatasetLabels(
        seed=seed,
        small=small,
        invoices=invoice_labels,
        spreadsheet_invoices=spreadsheet_labels,
        corrupt_files=corrupt_labels,
    )
    (out_dir / "labels.json").write_text(dataset.model_dump_json(indent=2), encoding="utf-8")
    return dataset


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--small", action="store_true", help="generate a reduced set for fast test runs")
    parser.add_argument(
        "--bundle", action="store_true", help="generate the 1,000-page bundle instead of the dev/test set"
    )
    parser.add_argument("--out", type=Path, default=Path("data/eval"))
    args = parser.parse_args()

    if args.bundle:
        bundle_dir = args.out / "bundle" if args.out == Path("data/eval") else args.out
        bundle_labels = build_bundle(seed=args.seed, out_dir=bundle_dir, small=args.small)
        print(
            f"Generated bundle: {bundle_labels.total_pages} pages, "
            f"{len(bundle_labels.invoices)} invoices, "
            f"{len(bundle_labels.blank_pages)} blank pages -> {bundle_dir}"
        )
        return

    dataset = generate_dataset(seed=args.seed, small=args.small, out_dir=args.out)
    print(
        f"Generated {len(dataset.invoices)} invoice files, "
        f"{len(dataset.spreadsheet_invoices)} ledger rows, "
        f"{len(dataset.corrupt_files)} corrupt files -> {args.out}"
    )


if __name__ == "__main__":
    main()
