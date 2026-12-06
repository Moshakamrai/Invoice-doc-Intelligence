"""Spreadsheet pipeline (SPEC §7): parses XLSX/XLS/CSV workbooks into
row-windows (for search indexing) and invoice-shaped row groups (for
extraction). Pure parsing/classification logic lives here; the Celery
tasks that persist rows and fan out work live in workers/tasks.py.

Three distinct representations of the same workbook, built independently:
1. ParsedSheet.rows -- every data row, used for row-window search text.
2. ColumnMapping -- which column index maps to which fixed target field,
   used only by invoice/line-item extraction.
3. InvoiceGroup -- rows grouped by invoice number (or one synthetic group
   per LINE_ITEMS_ONLY sheet), the actual extraction unit.
"""

import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal

import openpyxl
import xlrd
from charset_normalizer import from_path

from app.services.extraction import labels
from app.services.extraction.parsing import parse_amount, parse_date

ROW_WINDOW_SIZE = 200
HEADER_SCAN_ROWS = 20
MIN_NON_EMPTY_HEADER_CELLS = 3
MIN_SYNONYM_HITS = 2

# SPEC §7's own validation rule, written here (not constants.py) because
# this is the first rule_code this project writes at all -- M8 hasn't
# built the real validator yet. See PROGRESS.md M7 decisions log.
FORMULA_NOT_CALCULATED = "FORMULA_NOT_CALCULATED"

# The target field names a header cell can map to, matching
# extraction/schemas.py's HeaderMapping fields and labels.COLUMN_SYNONYMS's
# keys exactly.
TARGET_FIELDS = tuple(labels.COLUMN_SYNONYMS.keys())
_AMOUNT_FIELDS = ("subtotal", "tax", "total")
_LINE_ITEM_FIELDS = ("description", "quantity", "unit_price", "line_total")

SheetRole = Literal["INVOICE_HEADER", "LINE_ITEMS_ONLY", "UNROUTED"]


@dataclass
class ParsedRow:
    row_index: int  # 1-based, within the sheet, header row excluded
    cells: list  # raw cell values, same order as the header row
    formula_warnings: list[str] = field(default_factory=list)  # target field names


@dataclass
class ParsedSheet:
    name: str
    header_row: list[str] | None
    header_row_index: int | None  # 0-based index of the header row within raw_rows
    raw_rows: list[list]  # every row as read from the file, including the header row
    rows: list[ParsedRow]  # data rows only, after the header row


@dataclass
class ParsedWorkbook:
    sheets: list[ParsedSheet]


@dataclass
class ColumnMapping:
    # target field name -> column index into the header row, or None if unmapped
    columns: dict[str, int | None]
    mapped_header_text: dict[str, str]  # target field name -> the actual header cell text
    used_llm_fallback: bool = False


@dataclass
class RowWindow:
    row_start: int  # 1-based, inclusive, within the sheet's data rows
    row_end: int
    raw_text: str


@dataclass
class InvoiceGroup:
    invoice_number: str | None  # None for a LINE_ITEMS_ONLY sheet's synthetic group
    header_row_indices: list[int]  # ParsedRow.row_index values this group's header fields come from
    line_item_rows: list[ParsedRow]  # rows that become line items (empty for a summary-ledger group)
    formula_warnings: list[str]  # target field names seen with an uncalculated formula, across the group


def _normalize_header_cells(row: list) -> list[str]:
    return [str(cell).strip() if cell is not None else "" for cell in row]


def _count_synonym_hits(header_cells: list[str]) -> int:
    hits = 0
    for cell in header_cells:
        if not cell:
            continue
        normalized = labels.normalize_label(cell)
        if not normalized:
            continue
        for synonyms in labels.COLUMN_SYNONYMS.values():
            if any(labels.normalize_label(s) == normalized for s in synonyms) or labels.fuzzy_match_column(
                cell, synonyms
            ):
                hits += 1
                break
    return hits


def detect_header_row(raw_rows: list[list]) -> int | None:
    """SPEC's exact rule: the first row (within the top HEADER_SCAN_ROWS)
    with >= 3 non-empty text cells and >= 2 synonym hits against
    labels.COLUMN_SYNONYMS."""
    for row_index, row in enumerate(raw_rows[:HEADER_SCAN_ROWS]):
        cells = _normalize_header_cells(row)
        non_empty = sum(1 for c in cells if c)
        if non_empty < MIN_NON_EMPTY_HEADER_CELLS:
            continue
        if _count_synonym_hits(cells) >= MIN_SYNONYM_HITS:
            return row_index
    return None


def map_columns(header_row: list[str]) -> ColumnMapping:
    """Synonym-exact match first, rapidfuzz (>=85) fallback per header
    cell -- SPEC §7's column-mapping rule. A header cell maps to at most
    one target field (first field it matches, in TARGET_FIELDS order)."""
    columns: dict[str, int | None] = {field_name: None for field_name in TARGET_FIELDS}
    mapped_header_text: dict[str, str] = {}
    claimed_columns: set[int] = set()

    for field_name in TARGET_FIELDS:
        synonyms = labels.COLUMN_SYNONYMS[field_name]
        for col_index, cell in enumerate(header_row):
            if col_index in claimed_columns or not cell:
                continue
            normalized = labels.normalize_label(cell)
            exact = any(labels.normalize_label(s) == normalized for s in synonyms)
            if exact or labels.fuzzy_match_column(cell, synonyms):
                columns[field_name] = col_index
                mapped_header_text[field_name] = cell
                claimed_columns.add(col_index)
                break

    return ColumnMapping(columns=columns, mapped_header_text=mapped_header_text)


def classify_sheet(mapping: ColumnMapping) -> SheetRole:
    """Decision #5: column-mapping outcome decides routing, not sheet
    name. An invoice-number column + at least one amount column wins over
    the line-items-only shape if both are present (documented overlap
    case, not exercised by any real fixture)."""
    has_invoice_number = mapping.columns["invoice_number"] is not None
    has_amount = any(mapping.columns[f] is not None for f in _AMOUNT_FIELDS)
    if has_invoice_number and has_amount:
        return "INVOICE_HEADER"

    has_quantity = mapping.columns["quantity"] is not None
    has_unit_price = mapping.columns["unit_price"] is not None
    has_line_total = mapping.columns["line_total"] is not None
    if has_quantity and has_unit_price and has_line_total:
        return "LINE_ITEMS_ONLY"

    return "UNROUTED"


def _looks_like_totals_label(text: str) -> bool:
    return (
        labels.find_label_match(text, labels.TOTAL_LABELS) is not None
        or labels.find_label_match(text, labels.SUBTOTAL_LABELS) is not None
    )


def _is_totals_row(row: list) -> bool:
    """A row whose first non-empty cell is a TOTAL_LABELS/SUBTOTAL_LABELS
    label is a totals/summary row, not a data row -- even when that
    label text happens to land in the invoice-number column (a totals
    row has no real invoice number, so its first cell is often the only
    one populated)."""
    first_text = next((str(c).strip() for c in row if c not in (None, "")), "")
    if not first_text:
        return True  # entirely empty row
    return _looks_like_totals_label(first_text)


def _cell_is_formula_without_cache(raw_formula_row: list | None, col_index: int | None) -> bool:
    if raw_formula_row is None or col_index is None or col_index >= len(raw_formula_row):
        return False
    value = raw_formula_row[col_index]
    return isinstance(value, str) and value.startswith("=")


def parse_rows(
    raw_rows: list[list],
    header_row_index: int,
    raw_formula_rows: list[list] | None = None,
) -> list[ParsedRow]:
    """Builds ParsedRow entries for every row after the header row.
    `raw_formula_rows`, when given (XLSX only), is the same row range read
    with data_only=False -- used only to detect a formula cell that has no
    cached value (data_only=True gives None for that cell, indistinguishable
    from a genuinely empty cell without this second read)."""
    rows: list[ParsedRow] = []
    for offset, row in enumerate(raw_rows[header_row_index + 1 :]):
        row_index = offset + 1
        formula_row = (
            raw_formula_rows[header_row_index + 1 + offset]
            if raw_formula_rows is not None and header_row_index + 1 + offset < len(raw_formula_rows)
            else None
        )
        warnings = []
        for col_index, value in enumerate(row):
            if value is None and _cell_is_formula_without_cache(formula_row, col_index):
                warnings.append(col_index)
        rows.append(ParsedRow(row_index=row_index, cells=list(row), formula_warnings=warnings))
    return rows


def build_row_windows(sheet: ParsedSheet) -> list[RowWindow]:
    """Splits a sheet's data rows into ROW_WINDOW_SIZE-row windows, each
    window's raw_text built as "header: value" lines per row (SPEC's exact
    format) -- the search-index representation, independent of invoice
    extraction."""
    header = sheet.header_row or []
    windows: list[RowWindow] = []
    for start in range(0, len(sheet.rows), ROW_WINDOW_SIZE):
        chunk = sheet.rows[start : start + ROW_WINDOW_SIZE]
        if not chunk:
            continue
        lines = []
        for parsed_row in chunk:
            for col_index, value in enumerate(parsed_row.cells):
                if value in (None, ""):
                    continue
                header_label = header[col_index] if col_index < len(header) else f"col_{col_index}"
                lines.append(f"{header_label}: {value}")
        windows.append(
            RowWindow(row_start=chunk[0].row_index, row_end=chunk[-1].row_index, raw_text="\n".join(lines))
        )
    return windows


def group_invoice_rows(rows: list[ParsedRow], mapping: ColumnMapping) -> list[InvoiceGroup]:
    """SPEC's "Records" grouping rule for an INVOICE_HEADER-classified
    sheet: groups by (normalized) invoice number. Every invoice number
    appearing exactly once across the sheet is a summary-ledger shape
    (header fields only); any invoice number repeating across rows makes
    each of its rows a line item of that one group."""
    invoice_col = mapping.columns["invoice_number"]
    data_rows = [r for r in rows if not _is_totals_row(r.cells)]

    order: list[str] = []
    groups_by_number: dict[str, list[ParsedRow]] = {}
    for row in data_rows:
        has_invoice_col = invoice_col is not None and invoice_col < len(row.cells)
        raw_number = row.cells[invoice_col] if has_invoice_col else None
        number = str(raw_number).strip() if raw_number not in (None, "") else None
        if number is None:
            continue
        if number not in groups_by_number:
            groups_by_number[number] = []
            order.append(number)
        groups_by_number[number].append(row)

    result: list[InvoiceGroup] = []
    for number in order:
        group_rows = groups_by_number[number]
        is_summary_row = len(group_rows) == 1
        formula_warnings = _collect_formula_field_names(group_rows, mapping)
        result.append(
            InvoiceGroup(
                invoice_number=number,
                header_row_indices=[r.row_index for r in group_rows],
                line_item_rows=[] if is_summary_row else group_rows,
                formula_warnings=formula_warnings,
            )
        )
    return result


def build_line_items_only_group(rows: list[ParsedRow], mapping: ColumnMapping) -> InvoiceGroup:
    """Decision #5: one synthetic InvoiceGroup per LINE_ITEMS_ONLY sheet,
    invoice_number=None, every data row becomes a line item."""
    data_rows = [r for r in rows if not _is_totals_row(r.cells)]
    return InvoiceGroup(
        invoice_number=None,
        header_row_indices=[],
        line_item_rows=data_rows,
        formula_warnings=_collect_formula_field_names(data_rows, mapping),
    )


def _collect_formula_field_names(rows: list[ParsedRow], mapping: ColumnMapping) -> list[str]:
    col_to_field = {col: name for name, col in mapping.columns.items() if col is not None}
    names: list[str] = []
    for row in rows:
        for col_index in row.formula_warnings:
            field_name = col_to_field.get(col_index)
            if field_name and field_name not in names:
                names.append(field_name)
    return names


def cell_to_date(value, date_order) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        # A real date/datetime cell read by parse_workbook crosses the
        # Celery task boundary as its .isoformat() string (JSON has no
        # native date type) -- e.g. "2026-10-19T00:00:00". parse_date's
        # own format list doesn't cover that shape (it's tuned for text
        # actually printed in a document, not a Python isoformat
        # round-trip), so try it directly first. Falls back to parse_date
        # for a cell that was always a plain string in the source file.
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            pass
        parsed, _ = parse_date(value, date_order)
        return parsed
    return None


def cell_to_decimal(value) -> Decimal | None:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    if isinstance(value, str):
        parsed, _ = parse_amount(value)
        return parsed
    return None


def cell_to_str(value) -> str | None:
    if value in (None, ""):
        return None
    return str(value).strip() or None


# --- Workbook parsing per file kind ---------------------------------------


def _build_parsed_sheet(name: str, raw_rows: list[list]) -> ParsedSheet:
    header_row_index = detect_header_row(raw_rows)
    if header_row_index is None:
        return ParsedSheet(name=name, header_row=None, header_row_index=None, raw_rows=raw_rows, rows=[])
    header_row = _normalize_header_cells(raw_rows[header_row_index])
    rows = parse_rows(raw_rows, header_row_index)
    return ParsedSheet(
        name=name, header_row=header_row, header_row_index=header_row_index, raw_rows=raw_rows, rows=rows
    )


def _parse_xlsx(path: str) -> ParsedWorkbook:
    wb_values = openpyxl.load_workbook(path, read_only=True, data_only=True)
    wb_formulas = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        sheets = []
        for sheet_name in wb_values.sheetnames:
            ws_values = wb_values[sheet_name]
            ws_formulas = wb_formulas[sheet_name]
            raw_rows = [list(row) for row in ws_values.iter_rows(values_only=True)]
            raw_formula_rows = [list(row) for row in ws_formulas.iter_rows(values_only=True)]

            header_row_index = detect_header_row(raw_rows)
            if header_row_index is None:
                sheets.append(
                    ParsedSheet(
                        name=sheet_name, header_row=None, header_row_index=None, raw_rows=raw_rows, rows=[]
                    )
                )
                continue
            header_row = _normalize_header_cells(raw_rows[header_row_index])
            rows = parse_rows(raw_rows, header_row_index, raw_formula_rows)
            sheets.append(
                ParsedSheet(
                    name=sheet_name,
                    header_row=header_row,
                    header_row_index=header_row_index,
                    raw_rows=raw_rows,
                    rows=rows,
                )
            )
        return ParsedWorkbook(sheets=sheets)
    finally:
        wb_values.close()
        wb_formulas.close()


def _parse_xls(path: str) -> ParsedWorkbook:
    wb = xlrd.open_workbook(path)
    try:
        sheets = []
        for sheet_index in range(wb.nsheets):
            sheet = wb.sheet_by_index(sheet_index)
            raw_rows = []
            for r in range(sheet.nrows):
                row = []
                for c in range(sheet.ncols):
                    cell = sheet.cell(r, c)
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        row.append(xlrd.xldate_as_datetime(cell.value, wb.datemode))
                    elif cell.ctype == xlrd.XL_CELL_EMPTY:
                        row.append(None)
                    else:
                        row.append(cell.value)
                raw_rows.append(row)
            sheets.append(_build_parsed_sheet(sheet.name, raw_rows))
        return ParsedWorkbook(sheets=sheets)
    finally:
        wb.release_resources()


def _detect_csv_dialect(path: str, encoding: str) -> str:
    with open(path, encoding=encoding) as f:
        sample = f.read(4096)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        return ","


def _parse_csv(path: str) -> ParsedWorkbook:
    detected = from_path(path).best()
    encoding = str(detected.encoding) if detected is not None else "utf-8"
    delimiter = _detect_csv_dialect(path, encoding)

    with open(path, encoding=encoding, newline="") as f:
        reader = csv.reader(f, delimiter=delimiter)
        raw_rows = [row for row in reader]

    sheet_name = Path(path).stem
    return ParsedWorkbook(sheets=[_build_parsed_sheet(sheet_name, raw_rows)])


def parse_workbook(storage_path: str, file_kind: str) -> ParsedWorkbook:
    if file_kind == "XLSX":
        return _parse_xlsx(storage_path)
    if file_kind == "XLS":
        return _parse_xls(storage_path)
    if file_kind == "CSV":
        return _parse_csv(storage_path)
    raise ValueError(f"Unsupported spreadsheet file_kind: {file_kind}")
