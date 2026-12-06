"""Unit tests for services/spreadsheet.py's pure parsing/classification
logic: header detection, column mapping, sheet classification (decision
#5's 3-way routing), row handling, invoice grouping, and row-window
building. No DB/Docker needed -- mirrors test_heuristic.py's pattern of
testing against lightweight constructed data, not the real eval fixtures
(those are exercised by the integration tests and the manual spot-check).
"""

from datetime import date, datetime

from app.services.spreadsheet import (
    ParsedRow,
    ParsedSheet,
    build_line_items_only_group,
    build_row_windows,
    cell_to_date,
    cell_to_decimal,
    cell_to_str,
    classify_sheet,
    detect_header_row,
    group_invoice_rows,
    map_columns,
    parse_rows,
)

AP_LEDGER_HEADER = ["Invoice Number", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total"]
TIMESHEET_HEADER = ["Caregiver", "Date", "Hours", "Rate", "Amount"]
BILLING_SUMMARY_HEADER = ["Supplier", "Invoice Count", "Total Billed"]


# --- detect_header_row ------------------------------------------------------


def test_detect_header_row_at_index_zero():
    raw_rows = [AP_LEDGER_HEADER, ["INV-1", "2026-01-01", "Acme", "Beta", "90", "10", "100"]]
    assert detect_header_row(raw_rows) == 0


def test_detect_header_row_buried_below_a_title_row():
    raw_rows = [
        ["Accounts Payable Ledger — 2026", None, None],
        [None, None, None],
        AP_LEDGER_HEADER,
        ["INV-1", "2026-01-01", "Acme", "Beta", "90", "10", "100"],
    ]
    assert detect_header_row(raw_rows) == 2


def test_detect_header_row_returns_none_when_no_qualifying_row_exists():
    raw_rows = [["just", "some", "prose"], ["more", "random", "text"]]
    assert detect_header_row(raw_rows) is None


def test_detect_header_row_requires_at_least_three_non_empty_cells():
    # Only 2 non-empty cells, even though both are real synonyms -- must
    # not qualify (SPEC's exact >=3 non-empty requirement).
    raw_rows = [["Invoice Number", "Total", None]]
    assert detect_header_row(raw_rows) is None


# --- map_columns -------------------------------------------------------------


def test_map_columns_exact_synonym_hits():
    mapping = map_columns(AP_LEDGER_HEADER)
    assert mapping.columns["invoice_number"] == 0
    assert mapping.columns["invoice_date"] == 1
    assert mapping.columns["supplier_name"] == 2
    assert mapping.columns["customer_name"] == 3
    assert mapping.columns["subtotal"] == 4
    assert mapping.columns["tax"] == 5
    assert mapping.columns["total"] == 6


def test_map_columns_fuzzy_match_above_85_but_not_exact():
    # "Invoice Dates" scores 96 via rapidfuzz against "invoice date" --
    # not an exact synonym, but should still map via the fuzzy fallback.
    mapping = map_columns(["Invoice Number", "Invoice Dates", "Supplier"])
    assert mapping.columns["invoice_date"] == 1


def test_map_columns_leaves_unrelated_header_cell_unmapped():
    mapping = map_columns(["Invoice Number", "Random Column Header", "Supplier"])
    assert mapping.columns["invoice_date"] is None
    assert all(mapping.columns[f] != 1 for f in mapping.columns)


def test_map_columns_timesheet_header_maps_line_item_fields():
    mapping = map_columns(TIMESHEET_HEADER)
    assert mapping.columns["description"] == 0
    assert mapping.columns["quantity"] == 2
    assert mapping.columns["unit_price"] == 3
    assert mapping.columns["line_total"] == 4
    assert mapping.columns["invoice_number"] is None


# --- classify_sheet (decision #5) -------------------------------------------


def test_classify_sheet_ap_ledger_shape_is_invoice_header():
    mapping = map_columns(AP_LEDGER_HEADER)
    assert classify_sheet(mapping) == "INVOICE_HEADER"


def test_classify_sheet_timesheet_shape_is_line_items_only():
    mapping = map_columns(TIMESHEET_HEADER)
    assert classify_sheet(mapping) == "LINE_ITEMS_ONLY"


def test_classify_sheet_billing_summary_shape_is_unrouted():
    mapping = map_columns(BILLING_SUMMARY_HEADER)
    assert classify_sheet(mapping) == "UNROUTED"


def test_classify_sheet_overlap_case_invoice_header_wins():
    # Documented behavior: a sheet with BOTH an invoice-number column and
    # an amount column (subtotal/tax/total) AND hours/rate/amount-shaped
    # columns classifies as INVOICE_HEADER, not LINE_ITEMS_ONLY -- the
    # first branch wins (decision #5's flagged known limitation, asserted
    # here as explicit documented behavior). "Total" is the amount
    # column that makes this a real overlap, not just an invoice-number
    # column alone (which classify_sheet alone does not route to
    # INVOICE_HEADER -- see map_columns' own synonym rules).
    overlap_header = ["Invoice Number", "Caregiver", "Hours", "Rate", "Amount", "Total"]
    mapping = map_columns(overlap_header)
    assert mapping.columns["invoice_number"] == 0
    assert mapping.columns["line_total"] == 4
    assert mapping.columns["total"] == 5
    assert classify_sheet(mapping) == "INVOICE_HEADER"


# --- parse_rows: formula warnings, blank/totals rows, dates -----------------


def test_parse_rows_formula_cell_without_cache_flags_the_column():
    raw_rows = [AP_LEDGER_HEADER, ["INV-1", "2026-01-01", "Acme", "Beta", None, "10", "100"]]
    raw_formula_rows = [AP_LEDGER_HEADER, ["INV-1", "2026-01-01", "Acme", "Beta", "=50+40", "10", "100"]]
    rows = parse_rows(raw_rows, header_row_index=0, raw_formula_rows=raw_formula_rows)
    assert len(rows) == 1
    assert rows[0].formula_warnings == [4]
    assert rows[0].cells[4] is None


def test_parse_rows_without_formula_rows_never_flags_warnings():
    raw_rows = [AP_LEDGER_HEADER, ["INV-1", "2026-01-01", "Acme", "Beta", "90", "10", "100"]]
    rows = parse_rows(raw_rows, header_row_index=0)
    assert rows[0].formula_warnings == []


def test_parse_rows_real_date_object_passes_through_unchanged():
    raw_rows = [AP_LEDGER_HEADER, ["INV-1", date(2026, 10, 19), "Acme", "Beta", "90", "10", "100"]]
    rows = parse_rows(raw_rows, header_row_index=0)
    assert rows[0].cells[1] == date(2026, 10, 19)


# --- group_invoice_rows -------------------------------------------------------


def test_group_invoice_rows_unique_numbers_is_summary_ledger_shape():
    mapping = map_columns(AP_LEDGER_HEADER)
    rows = [
        ParsedRow(1, ["INV-1", "2026-01-01", "Acme", "Beta", "90", "10", "100"]),
        ParsedRow(2, ["INV-2", "2026-01-02", "Acme", "Gamma", "190", "19", "209"]),
    ]
    groups = group_invoice_rows(rows, mapping)
    assert [g.invoice_number for g in groups] == ["INV-1", "INV-2"]
    assert all(g.line_item_rows == [] for g in groups)
    assert groups[0].header_row_indices == [1]


def test_group_invoice_rows_repeated_number_becomes_line_items():
    mapping = map_columns(AP_LEDGER_HEADER)
    rows = [
        ParsedRow(1, ["INV-9", "2026-01-01", "Acme", "Beta", None, None, None]),
        ParsedRow(2, ["INV-9", None, None, None, None, None, None]),
        ParsedRow(3, ["INV-9", None, None, None, None, None, None]),
        ParsedRow(4, ["INV-10", "2026-01-02", "Acme", "Gamma", "50", "5", "55"]),
    ]
    groups = group_invoice_rows(rows, mapping)
    by_number = {g.invoice_number: g for g in groups}
    assert len(by_number["INV-9"].line_item_rows) == 3
    assert by_number["INV-10"].line_item_rows == []


def test_group_invoice_rows_skips_totals_row():
    # The totals label ("Total Due") lands in the invoice-number column
    # itself here (it's the first populated cell) -- verified live this
    # previously slipped through as a fake "invoice" because the old
    # totals-row check bailed out early the moment that column held any
    # text at all, never actually checking whether the text was a totals
    # label.
    mapping = map_columns(AP_LEDGER_HEADER)
    rows = [
        ParsedRow(1, ["INV-1", "2026-01-01", "Acme", "Beta", "90", "10", "100"]),
        ParsedRow(2, ["Total Due", None, None, None, None, None, "100"]),
    ]
    groups = group_invoice_rows(rows, mapping)
    assert [g.invoice_number for g in groups] == ["INV-1"]


def test_build_line_items_only_group_maps_every_row():
    mapping = map_columns(TIMESHEET_HEADER)
    rows = [
        ParsedRow(1, ["Jane Doe", "2026-01-01", 4, 25.0, 100.0]),
        ParsedRow(2, ["John Roe", "2026-01-02", 6, 22.5, 135.0]),
    ]
    group = build_line_items_only_group(rows, mapping)
    assert group.invoice_number is None
    assert len(group.line_item_rows) == 2


def test_build_line_items_only_group_formula_warning_resolves_to_field_name():
    mapping = map_columns(TIMESHEET_HEADER)
    rows = [ParsedRow(1, ["Jane Doe", "2026-01-01", 4, 25.0, None], formula_warnings=[4])]
    group = build_line_items_only_group(rows, mapping)
    assert group.formula_warnings == ["line_total"]


# --- build_row_windows --------------------------------------------------------


def test_build_row_windows_splits_450_rows_into_three_windows():
    header = ["Col A", "Col B"]
    rows = [ParsedRow(i + 1, [f"a{i}", f"b{i}"]) for i in range(450)]
    sheet = ParsedSheet(name="Big", header_row=header, header_row_index=0, raw_rows=[], rows=rows)
    windows = build_row_windows(sheet)
    assert len(windows) == 3
    assert (windows[0].row_start, windows[0].row_end) == (1, 200)
    assert (windows[1].row_start, windows[1].row_end) == (201, 400)
    assert (windows[2].row_start, windows[2].row_end) == (401, 450)


def test_build_row_window_raw_text_uses_header_value_format():
    header = ["Invoice Number", "Supplier"]
    rows = [ParsedRow(1, ["INV-1", "Acme"])]
    sheet = ParsedSheet(name="S", header_row=header, header_row_index=0, raw_rows=[], rows=rows)
    windows = build_row_windows(sheet)
    assert windows[0].raw_text == "Invoice Number: INV-1\nSupplier: Acme"


def test_build_row_windows_skips_empty_cells():
    header = ["A", "B"]
    rows = [ParsedRow(1, ["value", None])]
    sheet = ParsedSheet(name="S", header_row=header, header_row_index=0, raw_rows=[], rows=rows)
    windows = build_row_windows(sheet)
    assert windows[0].raw_text == "A: value"


def test_build_row_windows_empty_sheet_produces_no_windows():
    sheet = ParsedSheet(name="Empty", header_row=None, header_row_index=None, raw_rows=[], rows=[])
    assert build_row_windows(sheet) == []


# --- cell_to_date / cell_to_decimal / cell_to_str ----------------------------


def test_cell_to_date_passes_through_real_date_and_datetime():
    assert cell_to_date(date(2026, 10, 19), "MDY") == date(2026, 10, 19)
    assert cell_to_date(datetime(2026, 10, 19, 0, 0), "MDY") == date(2026, 10, 19)


def test_cell_to_date_parses_iso_string():
    assert cell_to_date("2026-10-19", "MDY") == date(2026, 10, 19)


def test_cell_to_date_parses_isoformat_datetime_string():
    # A real date/datetime cell crosses the Celery task boundary as its
    # .isoformat() string (JSON has no native date type) -- verified
    # live this previously came back null end-to-end: a genuine Excel
    # serial date cell (datetime(2026, 10, 19)) round-tripped through
    # _cell_to_json into "2026-10-19T00:00:00", which parse_date's format
    # list doesn't cover, and extract_spreadsheet_invoice silently wrote
    # a null invoice_date despite the source cell being a real date.
    assert cell_to_date("2026-10-19T00:00:00", "MDY") == date(2026, 10, 19)


def test_cell_to_date_none_for_unparseable_value():
    assert cell_to_date("not a date", "MDY") is None
    assert cell_to_date(None, "MDY") is None


def test_cell_to_decimal_parses_numeric_and_string_amounts():
    from decimal import Decimal

    assert cell_to_decimal(100.5) == Decimal("100.5")
    assert cell_to_decimal("1,234.56") == Decimal("1234.56")
    assert cell_to_decimal(None) is None


def test_cell_to_str_strips_and_nullifies_blank():
    assert cell_to_str("  hello  ") == "hello"
    assert cell_to_str("") is None
    assert cell_to_str(None) is None
