"""Unit tests for extraction/parsing.py: amount/date/currency parsing
edge cases (SPEC §6.2). No DB, no pipeline -- pure function tests.
"""

from decimal import Decimal

from app.services.extraction.parsing import parse_amount, parse_currency, parse_date


def test_parse_amount_plain_decimal():
    value, meta = parse_amount("482.50")
    assert value == Decimal("482.50")
    assert meta == {"eu_format": False}


def test_parse_amount_us_thousands_separator():
    value, meta = parse_amount("1,234.56")
    assert value == Decimal("1234.56")
    assert meta["eu_format"] is False


def test_parse_amount_eu_format_both_separators():
    value, meta = parse_amount("1.234,56")
    assert value == Decimal("1234.56")
    assert meta["eu_format"] is True


def test_parse_amount_eu_format_no_thousands_grouping():
    value, meta = parse_amount("1234,56")
    assert value == Decimal("1234.56")
    assert meta["eu_format"] is True


def test_parse_amount_parens_means_negative():
    value, _ = parse_amount("(123.45)")
    assert value == Decimal("-123.45")


def test_parse_amount_ambiguous_single_separator_defaults_to_us():
    # "1.234" with no second separator: documented default is US (period = decimal).
    value, meta = parse_amount("1.234")
    assert value == Decimal("1.234")
    assert meta["eu_format"] is False


def test_parse_amount_strips_currency_symbol():
    value, _ = parse_amount("$1,234.56")
    assert value == Decimal("1234.56")


def test_parse_amount_no_number_returns_none():
    value, meta = parse_amount("no amount here")
    assert value is None
    assert meta == {}


def test_parse_amount_empty_string_returns_none():
    assert parse_amount("") == (None, {})


def test_parse_date_iso_format():
    result, meta = parse_date("2026-08-28", "MDY")
    assert result.isoformat() == "2026-08-28"
    assert meta == {}


def test_parse_date_named_month_unambiguous_regardless_of_date_order():
    for order in ("MDY", "DMY", "YMD"):
        result, meta = parse_date("January 5, 2026", order)
        assert result.isoformat() == "2026-01-05"
        assert meta == {}


def test_parse_date_ambiguous_numeric_mdy():
    result, meta = parse_date("03/04/2026", "MDY")
    assert result.isoformat() == "2026-03-04"
    assert meta["ambiguous_date"] is True


def test_parse_date_ambiguous_numeric_dmy():
    result, _ = parse_date("03/04/2026", "DMY")
    assert result.isoformat() == "2026-04-03"


def test_parse_date_ambiguous_numeric_ymd_four_digit_year_first():
    result, _ = parse_date("2026/03/04", "YMD")
    assert result.isoformat() == "2026-03-04"


def test_parse_date_all_two_digit_groups_ymd():
    result, _ = parse_date("26-03-04", "YMD")
    assert result.isoformat() == "2026-03-04"


def test_parse_date_all_two_digit_groups_dmy():
    result, _ = parse_date("04-03-26", "DMY")
    assert result.isoformat() == "2026-03-04"


def test_parse_date_all_two_digit_groups_mdy():
    result, _ = parse_date("03-04-26", "MDY")
    assert result.isoformat() == "2026-03-04"


def test_parse_date_invalid_returns_none():
    assert parse_date("not a date", "MDY") == (None, {})


def test_parse_date_empty_returns_none():
    assert parse_date("", "MDY") == (None, {})


def test_parse_currency_iso_code_wins_over_symbol_in_same_text():
    result, meta = parse_currency("$100 USD", "USD")
    assert result == "USD"
    assert meta == {}


def test_parse_currency_euro_symbol_unambiguous():
    result, meta = parse_currency("€1.234,56", "USD")
    assert result == "EUR"
    assert meta == {}


def test_parse_currency_pound_symbol_unambiguous():
    result, _ = parse_currency("£50.00", "USD")
    assert result == "GBP"


def test_parse_currency_bare_dollar_sign_is_inferred():
    result, meta = parse_currency("$482.50", "USD")
    assert result == "USD"
    assert meta["inferred"] is True


def test_parse_currency_nothing_stated_returns_none():
    result, meta = parse_currency("482.50", "USD")
    assert result is None
    assert meta == {}
