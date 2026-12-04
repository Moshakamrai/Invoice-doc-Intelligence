"""Builds spreadsheet test fixtures: a multi-sheet XLSX ledger (mirrors
the seed-data plan in SPEC §16: AP Ledger / Caregiver Timesheets / Billing
Summary), an XLS version of the same ledger sheet, and CSV variants in
three encodings/delimiters."""

import random
from decimal import Decimal
from pathlib import Path

import openpyxl
import xlwt
from faker import Faker

from eval.invoice_data import GeneratedInvoice
from eval.labels_schema import SpreadsheetInvoiceLabel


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
    for row in _ledger_rows(invoices):
        ledger_ws.append([row[h] for h in headers])

    timesheet_ws = wb.create_sheet("Caregiver Timesheets")
    timesheet_ws.append(["Caregiver", "Date", "Hours", "Rate", "Amount"])
    rng = random.Random(99)
    faker = Faker()
    faker.seed_instance(99)
    for _ in range(10):
        hours = Decimal(str(rng.randint(2, 8)))
        rate = Decimal(str(rng.choice([22.5, 25.0, 27.5, 30.0])))
        timesheet_ws.append(
            [faker.name(), faker.date_between(start_date="-60d", end_date="today").isoformat(), float(hours),
             float(rate), float(hours * rate)]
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
    out_path.parent.mkdir(parents=True, exist_ok=True)
    headers = ["Invoice Number", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total"]
    rows = _ledger_rows(invoices)
    lines = [delimiter.join(headers)]
    for row in rows:
        lines.append(delimiter.join("" if row[h] is None else str(row[h]) for h in headers))
    out_path.write_text("\n".join(lines) + "\n", encoding=encoding)
