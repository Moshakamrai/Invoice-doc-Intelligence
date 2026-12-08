#!/usr/bin/env python3
"""One-off script producing SPEC §16's 7 named demo-seed files into
backend/seed/. Reuses eval/'s existing generator primitives (built for
the eval dataset, a different purpose, but the exact same underlying
file formats) rather than duplicating PDF/XLSX/scan-degradation logic.

Run once, manually, whenever the demo seed needs regenerating:
    .venv-eval/Scripts/python.exe eval/generate_demo_seed.py

The 7 output files are committed to git as static fixtures (Decision D1,
M14 plan) -- Playwright/Chromium (needed by PdfRenderer) is an eval-only
dependency, deliberately never part of the backend image, so this script
cannot run inside the backend container and these files cannot be
generated at backend startup.
"""

import random
from decimal import Decimal
from pathlib import Path

from faker import Faker

from eval.corrupt_set import build_corrupt_set
from eval.degrade import make_scanned_variant
from eval.invoice_data import GeneratedInvoice, generate_invoice
from eval.render_pdf import PdfRenderer
from eval.spreadsheets import write_ap_ledger_xlsx

OUT_DIR = Path(__file__).parent.parent / "backend" / "seed"
SEED = 2026  # fixed, for reproducibility -- not security-sensitive

# SPEC §16's exact domain: a US home-care agency buying medical supplies.
MEDSUPPLY_SUPPLIER = "MedSupply Partners"
HOMECARE_CUSTOMER = "Sunrise Home Care Agency"


def _named_invoice(
    rng: random.Random,
    faker: Faker,
    *,
    record_id: str,
    invoice_number: str,
    supplier_name: str,
    customer_name: str,
    planted_error: str | None = None,
) -> GeneratedInvoice:
    """generate_invoice's own domain lists are randomized (SUPPLIER_DOMAIN/
    CUSTOMER_DOMAIN) -- the demo seed needs specific, named, narratively
    stable values instead, so the structural fields (line items, totals,
    dates) come from generate_invoice and the identity fields are
    overridden afterward on both the label and the rendered template
    fields (the two must stay in sync, or the rendered PDF would show one
    name while field_metadata would be seeded from a different one)."""
    inv = generate_invoice(
        rng,
        faker,
        record_id=record_id,
        template_id="A",
        split="dev",
        planted_error=planted_error,
    )
    inv.label.invoice_number = invoice_number
    inv.label.supplier_name = supplier_name
    inv.label.customer_name = customer_name
    inv.rendered_fields["invoice_number"] = invoice_number
    inv.rendered_fields["supplier_name"] = supplier_name
    inv.rendered_fields["customer_name"] = customer_name
    return inv


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED)
    faker = Faker()
    faker.seed_instance(SEED)

    with PdfRenderer() as renderer:
        # 1. clean_invoice_medsupply.pdf -- digital, passes every rule.
        clean = _named_invoice(
            rng,
            faker,
            record_id="demo_clean",
            invoice_number="INV-20001",
            supplier_name=MEDSUPPLY_SUPPLIER,
            customer_name=HOMECARE_CUSTOMER,
        )
        clean_path = OUT_DIR / "clean_invoice_medsupply.pdf"
        renderer.render_to_pdf("A", clean.rendered_fields, clean_path)
        print(f"wrote {clean_path}")

        # 2. invoice_math_error.pdf -- line-item and total mismatch.
        # generate_invoice's own LINE_ITEM_MATH_MISMATCH only breaks the
        # line-item/subtotal relationship; SPEC also wants the *total*
        # wrong, so total is bumped again after rendering fields are built.
        math_error = _named_invoice(
            rng,
            faker,
            record_id="demo_math_error",
            invoice_number="INV-20002",
            supplier_name=MEDSUPPLY_SUPPLIER,
            customer_name=HOMECARE_CUSTOMER,
            planted_error="LINE_ITEM_MATH_MISMATCH",
        )
        bad_total = (math_error.label.total or Decimal("0")) + Decimal("10.00")
        math_error.label.total = bad_total
        math_error.rendered_fields["total_str"] = f"{bad_total:,.2f}"
        math_error_path = OUT_DIR / "invoice_math_error.pdf"
        renderer.render_to_pdf("A", math_error.rendered_fields, math_error_path)
        print(f"wrote {math_error_path}")

        # 5. duplicate_of_clean_invoice.pdf -- different bytes, same
        # invoice number + supplier as item 1 -> DUPLICATE_INVOICE.
        duplicate = _named_invoice(
            rng,
            faker,
            record_id="demo_duplicate",
            invoice_number=clean.label.invoice_number,
            supplier_name=clean.label.supplier_name,
            customer_name=HOMECARE_CUSTOMER,
        )
        duplicate_path = OUT_DIR / "duplicate_of_clean_invoice.pdf"
        # template B, not A: different layout -> genuinely different bytes,
        # not just a resave of the same render.
        renderer.render_to_pdf("B", duplicate.rendered_fields, duplicate_path)
        print(f"wrote {duplicate_path}")

    # 3. scanned_invoice_noisy.png -- rotated ~3deg, blurred, low contrast
    # (Tier 2 OCR). Degrades the already-rendered clean invoice's PDF.
    scanned_path = OUT_DIR / "scanned_invoice_noisy.png"
    make_scanned_variant(clean_path, scanned_path, file_format="png", seed=SEED)
    print(f"wrote {scanned_path}")

    # 4. vendor_ledger_q3.xlsx -- AP Ledger / Caregiver Timesheets /
    # Billing Summary, with one planted unit-price mismatch in the ledger.
    ledger_inv_1 = _named_invoice(
        rng,
        faker,
        record_id="ledger_1",
        invoice_number="INV-30001",
        supplier_name=MEDSUPPLY_SUPPLIER,
        customer_name=HOMECARE_CUSTOMER,
    )
    # Planted unit-price mismatch: AP Ledger rows are header-only summaries
    # (no line items, confirmed live in write_ap_ledger_xlsx) -- validator.py's
    # SUBTOTAL_MISMATCH rule requires line_items and can never fire against
    # this sheet shape. TOTAL_MISMATCH only needs subtotal/tax/total, which
    # the ledger row does have -- bump total by $10 after generation so
    # subtotal + tax != total by a real, detectable margin.
    ledger_inv_2 = _named_invoice(
        rng,
        faker,
        record_id="ledger_2",
        invoice_number="INV-30002",
        supplier_name=MEDSUPPLY_SUPPLIER,
        customer_name=HOMECARE_CUSTOMER,
    )
    ledger_inv_2.label.total = (ledger_inv_2.label.total or Decimal("0")) + Decimal("10.00")
    ledger_path = OUT_DIR / "vendor_ledger_q3.xlsx"
    write_ap_ledger_xlsx([ledger_inv_1, ledger_inv_2], ledger_path)
    print(f"wrote {ledger_path}")

    # 6/7. corrupted.pdf (truncated) and locked.pdf (password) -- reuse
    # corrupt_set.py's own builders, which already produce exactly these
    # two file shapes (named truncated.pdf/locked.pdf there -- renamed
    # corrupted.pdf here to match SPEC §16's literal filename).
    corrupt_labels = build_corrupt_set(OUT_DIR)
    truncated_src = OUT_DIR / "truncated.pdf"
    corrupted_path = OUT_DIR / "corrupted.pdf"
    truncated_src.rename(corrupted_path)
    print(f"wrote {corrupted_path}")
    print(f"wrote {OUT_DIR / 'locked.pdf'}")

    # build_corrupt_set produces its own full 8-file corrupt set (zero-byte,
    # random-bytes, fake-image, empty-csv, broken-zip-xlsx) as a side
    # effect of reuse -- only truncated/locked are SPEC §16 demo files;
    # delete the rest so backend/seed/ contains exactly the 7 named files.
    demo_filenames = {
        "clean_invoice_medsupply.pdf",
        "invoice_math_error.pdf",
        "scanned_invoice_noisy.png",
        "vendor_ledger_q3.xlsx",
        "duplicate_of_clean_invoice.pdf",
        "corrupted.pdf",
        "locked.pdf",
    }
    for label in corrupt_labels:
        extra_path = OUT_DIR / label.relative_path
        if extra_path.name not in demo_filenames and extra_path.exists():
            extra_path.unlink()

    final_files = sorted(p.name for p in OUT_DIR.iterdir() if p.is_file())
    print("\nbackend/seed/ now contains:", final_files)
    assert set(final_files) == demo_filenames, f"unexpected file set: {final_files}"


if __name__ == "__main__":
    main()
