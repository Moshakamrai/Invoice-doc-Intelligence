"""Builds spreadsheet test fixtures: a multi-sheet XLSX ledger (mirrors
the seed-data plan in SPEC §16: AP Ledger / Caregiver Timesheets / Billing
Summary), an XLS version of the same ledger sheet, and CSV variants in
three encodings/delimiters."""

import random
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
import xlwt
from faker import Faker

from eval.invoice_data import GeneratedInvoice
from eval.labels_schema import LineItemLabel, SpreadsheetInvoiceLabel


def _ledger_rows(invoices: list[GeneratedInvoice]) -> list[dict]:
    rows = []
    for inv in invoices:
        label = inv.label
        rows.append(
            {
                "Invoice Number": label.invoice_number or "",
                "Invoice Date": label.invoice_date or "",
                "Supplier": label.supplier_name or "",
                "Customer": label.customer_name or "",
                "Subtotal": float(label.subtotal) if label.subtotal is not None else None,
                "Tax": float(label.tax) if label.tax is not None else None,
                "Total": float(label.total) if label.total is not None else None,
            }
        )
    return rows


def write_ap_ledger_xlsx(invoices: list[GeneratedInvoice], out_path: Path) -> list[SpreadsheetInvoiceLabel]:
    """Writes the multi-sheet XLSX and returns ground-truth labels for the
    AP Ledger sheet's rows (one row = one invoice summary)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()

    ledger_ws = wb.active
    ledger_ws.title = "AP Ledger"
    headers = ["Invoice Number", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total"]
    ledger_ws.append(headers)
    date_col_index = headers.index("Invoice Date")
    for i, row in enumerate(_ledger_rows(invoices)):
        ledger_ws.append([row[h] for h in headers])
        if i == 0:
            # Real Excel date serial for the first row only -- the rest keep
            # the plain-ISO-string convention so both situations SPEC's
            # row-handling rule describes ("Excel serial dates and
            # datetimes -> date") are represented in one fixture, not
            # papered over by making every row the same shape.
            written_row = ledger_ws.max_row
            ledger_ws.cell(row=written_row, column=date_col_index + 1).value = date.fromisoformat(
                invoices[0].label.invoice_date
            )

    timesheet_ws = wb.create_sheet("Caregiver Timesheets")
    timesheet_ws.append(["Caregiver", "Date", "Hours", "Rate", "Amount"])
    rng = random.Random(99)
    faker = Faker()
    faker.seed_instance(99)
    timesheet_line_items: list[LineItemLabel] = []
    for _ in range(10):
        hours = Decimal(str(rng.randint(2, 8)))
        rate = Decimal(str(rng.choice([22.5, 25.0, 27.5, 30.0])))
        caregiver = faker.name()
        amount = hours * rate
        timesheet_ws.append(
            [caregiver, faker.date_between(start_date="-60d", end_date="today").isoformat(), float(hours),
             float(rate), float(amount)]
        )
        timesheet_line_items.append(
            LineItemLabel(description=caregiver, quantity=hours, unit_price=rate, line_total=amount)
        )

    summary_ws = wb.create_sheet("Billing Summary")
    summary_ws.append(["Supplier", "Invoice Count", "Total Billed"])
    by_supplier: dict[str, list[Decimal]] = {}
    for inv in invoices:
        if inv.label.supplier_name and inv.label.total is not None:
            by_supplier.setdefault(inv.label.supplier_name, []).append(inv.label.total)
    for supplier, totals in by_supplier.items():
        summary_ws.append([supplier, len(totals), float(sum(totals))])

    wb.save(out_path)

    labels = []
    for idx, inv in enumerate(invoices):
        label = inv.label
        labels.append(
            SpreadsheetInvoiceLabel(
                record_id=f"ledger_{idx}",
                relative_path=str(out_path.name),
                sheet_name="AP Ledger",
                invoice_number=label.invoice_number,
                invoice_date=label.invoice_date,
                supplier_name=label.supplier_name,
                customer_name=label.customer_name,
                currency=label.currency,
                subtotal=label.subtotal,
                tax=label.tax,
                total=label.total,
                line_items=[],
                planted_errors=label.planted_errors,
            )
        )

    # Synthetic per-sheet ground truth for "Caregiver Timesheets" (SPEC §7:
    # timesheet/billing sheets with hours/rate/amount columns map to line
    # items under one synthetic parent record, not per-row invoices) --
    # decision #5/#7: this is the only labeled line-item-only sheet; "Billing
    # Summary" is deliberately left unlabeled since it produces no invoice
    # records at all.
    labels.append(
        SpreadsheetInvoiceLabel(
            record_id="ledger_timesheet",
            relative_path=str(out_path.name),
            sheet_name="Caregiver Timesheets",
            invoice_number=None,
            invoice_date=None,
            supplier_name=None,
            customer_name=None,
            currency=None,
            subtotal=None,
            tax=None,
            total=None,
            line_items=timesheet_line_items,
            planted_errors=[],
        )
    )
    return labels


def write_ap_ledger_xls(invoices: list[GeneratedInvoice], out_path: Path) -> None:
    """Same AP Ledger data as a legacy .xls file (openpyxl cannot write
    this format; xlwt is the standard pure-Python writer for it)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = xlwt.Workbook()
    ws = wb.add_sheet("AP Ledger")
    headers = ["Invoice Number", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total"]
    for col, header in enumerate(headers):
        ws.write(0, col, header)
    for row_idx, row in enumerate(_ledger_rows(invoices), start=1):
        for col, header in enumerate(headers):
            ws.write(row_idx, col, row[header])
    wb.save(str(out_path))


def write_ledger_csv(
    invoices: list[GeneratedInvoice], out_path: Path, *, encoding: str, delimiter: str
) -> None:
    """`invoices` is never mutated -- when `encoding` is a non-ASCII-capable
    codec (e.g. latin-1), the first row's supplier name is given a genuinely
    non-ASCII accented override (e.g. "Riverside Médical Distributors")
    purely for this CSV write, via `InvoiceLabel.model_copy`, so the file's
    bytes actually differ from the UTF-8 variant and charset-normalizer's
    encoding detection has something real to detect. Verified live: without
    this, all three CSV variants (including the one literally named
    "latin1") contained zero bytes above 0x7F, making the "three encodings"
    test case indistinguishable from plain ASCII in every variant."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    headers = ["Invoice Number", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total"]

    working_invoices = invoices
    if encoding.lower() in ("latin-1", "latin1", "iso-8859-1") and invoices:
        accented_label = invoices[0].label.model_copy(
            update={"supplier_name": "Riverside Médical Distributors"}
        )
        working_invoices = [
            GeneratedInvoice(label=accented_label, rendered_fields=invoices[0].rendered_fields),
            *invoices[1:],
        ]

    rows = _ledger_rows(working_invoices)
    lines = [delimiter.join(headers)]
    for row in rows:
        lines.append(delimiter.join("" if row[h] is None else str(row[h]) for h in headers))
    out_path.write_text("\n".join(lines) + "\n", encoding=encoding)
