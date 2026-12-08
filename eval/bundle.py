"""Builds the SPEC §17 `--bundle`: a single merged ~1,000-page PDF
(~300 invoices, ~30% scanned pages, a few blank pages) plus a matching
`ledger.xlsx` with ~5% planted discrepancies. Ground truth is written
to `bundle_labels.json` (eval/labels_schema.py's BundleLabels) before
the merge, same "ground truth first" discipline generate_dataset.py's
own dataset uses.

This is a bespoke script (not an extension of generate_dataset.py's
per-template loop) because the bundle's shape -- many invoices,
interleaved scan quality, one single merged document -- doesn't fit
that loop's "one file per invoice" structure. Follows
eval/generate_demo_seed.py's established pattern instead: import eval
primitives directly, compose them, mutate .label fields post-generation
to plant errors.
"""

import random
import tempfile
from pathlib import Path

import pymupdf
from faker import Faker

from eval.degrade import make_scanned_variant
from eval.invoice_data import GeneratedInvoice, generate_invoice
from eval.labels_schema import BundleInvoiceLabel, BundleLabels
from eval.render_pdf import PdfRenderer
from eval.spreadsheets import write_ap_ledger_xlsx

ALL_TEMPLATES = ["A", "B", "C", "D", "E"]

# Multi-page invoices (via generate_invoice's multi_page=True, ~2 real
# PDF pages at these templates' row heights) bring the page total up to
# ~1,000 without needing 1,000 separate single-page invoices -- closer
# to SPEC's "~300 invoices" sizing.
MULTI_PAGE_FRACTION = 0.15
SCANNED_FRACTION = 0.30
DISCREPANCY_FRACTION = 0.05
BLANK_PAGE_COUNT = 4


def _plan_invoice_count(small: bool) -> int:
    return 8 if small else 300


def _build_invoices(rng: random.Random, faker: Faker, count: int) -> list[GeneratedInvoice]:
    invoices = []
    for i in range(count):
        template_id = ALL_TEMPLATES[i % len(ALL_TEMPLATES)]
        multi_page = rng.random() < MULTI_PAGE_FRACTION
        inv = generate_invoice(
            rng,
            faker,
            record_id=f"bundle_{i:04d}",
            template_id=template_id,
            split="dev" if template_id in ("A", "B", "C") else "test",
            multi_page=multi_page,
        )
        invoices.append(inv)
    return invoices


def _plant_ledger_discrepancies(rng: random.Random, invoices: list[GeneratedInvoice]) -> set[str]:
    """Bumps ~5% of invoices' totals so subtotal + tax != total in the
    ledger -- same pattern eval/generate_demo_seed.py uses (mutate
    .label.total post-generation), returns the set of record_ids planted
    so the benchmark's ground truth can report which ones to expect a
    TOTAL_MISMATCH recall hit on."""
    discrepancy_count = max(1, round(len(invoices) * DISCREPANCY_FRACTION))
    chosen = rng.sample(invoices, k=min(discrepancy_count, len(invoices)))
    planted_ids = set()
    for inv in chosen:
        inv.label.total = (inv.label.total or 0) + 10
        planted_ids.add(inv.label.record_id)
    return planted_ids


def build_bundle(seed: int, out_dir: Path, *, small: bool = False) -> BundleLabels:
    """Renders every invoice once, degrades ~30% of them to scanned
    quality, merges everything (plus a few blank pages) into one
    `bundle.pdf`, and writes the matching `ledger.xlsx` + ground truth.
    `small=True` shrinks invoice count for fast test runs, same
    reasoning as generate_dataset.py's own --small flag."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    faker = Faker()
    faker.seed_instance(seed)

    invoice_count = _plan_invoice_count(small)
    invoices = _build_invoices(rng, faker, invoice_count)

    # Planting ledger discrepancies mutates .label.total in place, so it
    # must happen before write_ap_ledger_xlsx reads the labels, and
    # before the PDF is rendered isn't required (the rendered PDF shows
    # whatever rendered_fields already said -- the mismatch is between
    # the ledger's stated total and subtotal+tax, not between the PDF
    # and the ledger).
    planted_ledger_ids = _plant_ledger_discrepancies(rng, invoices)

    scanned_record_ids = {
        inv.label.record_id for inv in rng.sample(invoices, k=round(len(invoices) * SCANNED_FRACTION))
    }

    bundle_invoice_labels: list[BundleInvoiceLabel] = []
    merged = pymupdf.open()
    next_page = 1  # 1-indexed, for ground truth

    with tempfile.TemporaryDirectory(prefix="eval_bundle_render_") as tmp_dir_str, PdfRenderer() as renderer:
        tmp_dir = Path(tmp_dir_str)
        for inv in invoices:
            digital_path = tmp_dir / f"{inv.label.record_id}.pdf"
            renderer.render_to_pdf(inv.label.template_id, inv.rendered_fields, digital_path)

            is_scanned = inv.label.record_id in scanned_record_ids
            if is_scanned:
                source_path = tmp_dir / f"{inv.label.record_id}_scan.pdf"
                make_scanned_variant(digital_path, source_path, file_format="pdf", seed=rng.randint(0, 2**31))
            else:
                source_path = digital_path

            src_doc = pymupdf.open(source_path)
            try:
                page_count = src_doc.page_count
                merged.insert_pdf(src_doc)
            finally:
                src_doc.close()

            bundle_invoice_labels.append(
                BundleInvoiceLabel(
                    record_id=inv.label.record_id,
                    template_id=inv.label.template_id,
                    page_start=next_page,
                    page_end=next_page + page_count - 1,
                    is_scanned=is_scanned,
                    invoice_number=inv.label.invoice_number,
                    invoice_date=inv.label.invoice_date,
                    supplier_name=inv.label.supplier_name,
                    customer_name=inv.label.customer_name,
                    currency=inv.label.currency,
                    subtotal=inv.label.subtotal,
                    tax=inv.label.tax,
                    total=inv.label.total,
                    line_items=inv.label.line_items,
                    planted_errors=(
                        ["TOTAL_MISMATCH"] if inv.label.record_id in planted_ledger_ids else []
                    ),
                )
            )
            next_page += page_count

    # A handful of genuinely blank pages, scattered through the merged
    # document rather than only at the end, so segmentation has to
    # actually handle them mid-stream (SPEC: "a few blank pages").
    blank_pages: list[int] = []
    total_pages_before_blanks = merged.page_count
    for i in range(BLANK_PAGE_COUNT):
        insert_at = min(
            total_pages_before_blanks, (i + 1) * total_pages_before_blanks // (BLANK_PAGE_COUNT + 1)
        )
        merged.insert_page(insert_at)
        blank_pages.append(insert_at + 1)  # 1-indexed page number of the new blank page
        # Every bundle invoice label recorded a page range before this
        # blank page was inserted; shift any range that starts at or
        # after the insertion point by one page.
        for label in bundle_invoice_labels:
            if label.page_start > insert_at:
                label.page_start += 1
                label.page_end += 1

    bundle_pdf_path = out_dir / "bundle.pdf"
    merged.save(bundle_pdf_path)
    total_pages = merged.page_count
    merged.close()

    ledger_path = out_dir / "ledger.xlsx"
    ledger_invoice_labels = write_ap_ledger_xlsx(invoices, ledger_path)

    bundle_labels = BundleLabels(
        seed=seed,
        total_pages=total_pages,
        blank_pages=sorted(blank_pages),
        invoices=bundle_invoice_labels,
        ledger_relative_path=ledger_path.name,
        ledger_invoices=ledger_invoice_labels,
    )
    (out_dir / "bundle_labels.json").write_text(bundle_labels.model_dump_json(indent=2), encoding="utf-8")
    return bundle_labels
