"""Unit tests for services/cross_verify.py (SPEC §9). Pure
matching/comparison functions against constructed InvoiceSnapshot/
LineItemSnapshot data -- no DB, mirroring validator.py's own
test_validator.py pattern.
"""

import time
import uuid
from datetime import date, timedelta
from decimal import Decimal

from app.services import cross_verify as cv


def _invoice(
    *,
    inv_id=None,
    invoice_number="INV-1",
    normalized_invoice_number="INV1",
    supplier_name="Acme",
    normalized_supplier="acme",
    invoice_date=date(2026, 1, 1),
    currency="USD",
    subtotal=None,
    tax=None,
    total=Decimal("100"),
    line_items=None,
) -> cv.InvoiceSnapshot:
    return cv.InvoiceSnapshot(
        id=inv_id or str(uuid.uuid4()),
        invoice_number=invoice_number,
        normalized_invoice_number=normalized_invoice_number,
        supplier_name=supplier_name,
        normalized_supplier=normalized_supplier,
        invoice_date=invoice_date,
        currency=currency,
        subtotal=subtotal,
        tax=tax,
        total=total,
        line_items=line_items or [],
    )


def _line(line_order=0, description="Widget", quantity=None, unit_price=None, line_total=None):
    return cv.LineItemSnapshot(
        line_order=line_order,
        description=description,
        quantity=quantity,
        unit_price=unit_price,
        line_total=line_total,
    )


# --- match_invoices: three ordered passes -----------------------------------


def test_exact_normalized_number_match():
    s = _invoice(inv_id="s", invoice_number="INV-1001", normalized_invoice_number="INV1001")
    t = _invoice(inv_id="t", invoice_number="INV-1001", normalized_invoice_number="INV1001")
    pairs, us, ut = cv.match_invoices([s], [t], date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    assert len(pairs) == 1
    assert pairs[0].matched_by_fuzzy_key is False
    assert us == [] and ut == []


def test_fuzzy_key_match_above_90():
    s = _invoice(inv_id="s", normalized_invoice_number="INVOICE1O23")
    t = _invoice(inv_id="t", normalized_invoice_number="INVOICE1023")
    pairs, us, ut = cv.match_invoices([s], [t], date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    assert len(pairs) == 1
    assert pairs[0].matched_by_fuzzy_key is True


def test_no_fuzzy_match_below_90_falls_through_to_fallback_or_unmatched():
    s = _invoice(inv_id="s", normalized_invoice_number="COMPLETELYDIFFERENT")
    t = _invoice(inv_id="t", normalized_invoice_number="XYZ123")
    pairs, us, ut = cv.match_invoices([s], [t], date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    # Same supplier/date/total by default fixture values -- fallback (2c) still matches.
    assert len(pairs) == 1
    assert pairs[0].matched_by_fuzzy_key is False


def test_fallback_match_on_supplier_date_total():
    s = _invoice(
        inv_id="s",
        normalized_invoice_number="AAA",
        supplier_name="Beta Supplies",
        invoice_date=date(2026, 2, 1),
    )
    t = _invoice(
        inv_id="t",
        normalized_invoice_number="BBB",
        supplier_name="Beta Supplies",
        invoice_date=date(2026, 2, 2),
    )
    pairs, us, ut = cv.match_invoices([s], [t], date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    assert len(pairs) == 1


def test_fallback_rejected_when_date_outside_tolerance():
    s = _invoice(inv_id="s", normalized_invoice_number="AAA", invoice_date=date(2026, 2, 1))
    t = _invoice(inv_id="t", normalized_invoice_number="BBB", invoice_date=date(2026, 2, 10))
    pairs, us, ut = cv.match_invoices([s], [t], date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    assert pairs == []
    assert len(us) == 1 and len(ut) == 1


def test_fallback_rejected_when_total_outside_tolerance():
    s = _invoice(inv_id="s", normalized_invoice_number="AAA", total=Decimal("100"))
    t = _invoice(inv_id="t", normalized_invoice_number="BBB", total=Decimal("150"))
    pairs, us, ut = cv.match_invoices([s], [t], date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    assert pairs == []


def test_no_match_zero_pairs():
    s = _invoice(inv_id="s")
    pairs, us, ut = cv.match_invoices([s], [], date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    assert pairs == []
    assert us == [s]


def test_exact_match_wins_over_a_weaker_match_claiming_the_same_target_pool():
    """D5: process the whole set through 2a before touching 2b -- a
    stronger match must not be stolen by a weaker one evaluated out of
    order."""
    a = _invoice(inv_id="a", normalized_invoice_number="INV100")
    b1 = _invoice(inv_id="b1", normalized_invoice_number="INV100")  # exact match for a
    b2 = _invoice(inv_id="b2", normalized_invoice_number="INV1OO")  # fuzzy-close to a too
    pairs, us, ut = cv.match_invoices([a], [b1, b2], date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    assert len(pairs) == 1
    assert pairs[0].target.id == "b1"
    assert [t.id for t in ut] == ["b2"]


# --- pair_line_items ----------------------------------------------------------


def test_pair_line_items_exact_description_match():
    s_items = [_line(0, "Widget Small"), _line(1, "Widget Large")]
    t_items = [_line(0, "Widget Large"), _line(1, "Widget Small")]
    pairs, unp_s, unp_t = cv.pair_line_items(s_items, t_items)
    assert len(pairs) == 2
    paired_descriptions = {(s.description, t.description) for s, t in pairs}
    assert paired_descriptions == {("Widget Small", "Widget Small"), ("Widget Large", "Widget Large")}
    assert unp_s == [] and unp_t == []


def test_pair_line_items_ambiguous_case_higher_score_wins():
    # "Consulting Services" clears the >=80 threshold against BOTH targets
    # (100 vs. the exact extension, 65 against "Professional Services" --
    # below threshold, so only one candidate pair even exists above 80).
    # The real ambiguity: iterating source items in list order would meet
    # "Consulting Services" before "Office Supplies", but "Office Supplies"
    # has the only exact (100) match for ITS target, while "Consulting
    # Services" only scores 100 against a DIFFERENT target than the one
    # listed first. Sorting all candidates by score descending (not by
    # iteration order) must still let both exact matches win.
    s_items = [_line(0, "Consulting Services"), _line(1, "Office Supplies")]
    t_items = [_line(0, "Office Supplies"), _line(1, "Consulting Services - January")]
    pairs, unp_s, unp_t = cv.pair_line_items(s_items, t_items)
    assert len(pairs) == 2
    paired_descriptions = {(s.description, t.description) for s, t in pairs}
    assert paired_descriptions == {
        ("Consulting Services", "Consulting Services - January"),
        ("Office Supplies", "Office Supplies"),
    }


def test_pair_line_items_below_threshold_unpaired():
    s_items = [_line(0, "Completely Unrelated Item")]
    t_items = [_line(0, "Widget")]
    pairs, unp_s, unp_t = cv.pair_line_items(s_items, t_items)
    assert pairs == []
    assert unp_s == s_items
    assert unp_t == t_items


# --- compare_pair --------------------------------------------------------------


def test_compare_pair_identical_invoices_no_discrepancies():
    s = _invoice(inv_id="s", subtotal=Decimal("90"), tax=Decimal("10"), total=Decimal("100"))
    t = _invoice(inv_id="t", subtotal=Decimal("90"), tax=Decimal("10"), total=Decimal("100"))
    pair = cv.MatchedPair(source=s, target=t)
    discs = cv.compare_pair(pair, total_tolerance=Decimal("0.01"))
    assert discs == []


def test_compare_pair_total_mismatch():
    s = _invoice(inv_id="s", total=Decimal("100"))
    t = _invoice(inv_id="t", total=Decimal("150"))
    pair = cv.MatchedPair(source=s, target=t)
    discs = cv.compare_pair(pair, total_tolerance=Decimal("0.01"))
    total_discs = [d for d in discs if d.field == "total"]
    assert len(total_discs) == 1
    assert total_discs[0].type == "VALUE_MISMATCH"
    assert total_discs[0].diff == "-50"


def test_compare_pair_date_mismatch():
    s = _invoice(inv_id="s", invoice_date=date(2026, 1, 1))
    t = _invoice(inv_id="t", invoice_date=date(2026, 1, 5))
    pair = cv.MatchedPair(source=s, target=t)
    discs = cv.compare_pair(pair, total_tolerance=Decimal("0.01"))
    assert any(d.field == "invoice_date" for d in discs)


def test_compare_pair_currency_mismatch():
    s = _invoice(inv_id="s", currency="USD")
    t = _invoice(inv_id="t", currency="EUR")
    pair = cv.MatchedPair(source=s, target=t)
    discs = cv.compare_pair(pair, total_tolerance=Decimal("0.01"))
    currency_discs = [d for d in discs if d.field == "currency"]
    assert len(currency_discs) == 1


def test_compare_pair_fuzzy_key_flagged_info():
    s = _invoice(inv_id="s", invoice_number="INVOICE1O23")
    t = _invoice(inv_id="t", invoice_number="INVOICE1023")
    pair = cv.MatchedPair(source=s, target=t, matched_by_fuzzy_key=True)
    discs = cv.compare_pair(pair, total_tolerance=Decimal("0.01"))
    fuzzy_discs = [d for d in discs if d.type == "MATCHED_BY_FUZZY_KEY"]
    assert len(fuzzy_discs) == 1
    assert fuzzy_discs[0].severity == "INFO"


def test_compare_pair_missing_line_items_both_directions():
    s = _invoice(inv_id="s", line_items=[_line(0, "Only In Source")])
    t = _invoice(inv_id="t", line_items=[_line(0, "Only In Target")])
    pair = cv.MatchedPair(source=s, target=t)
    discs = cv.compare_pair(pair, total_tolerance=Decimal("0.01"))
    assert any(d.type == "MISSING_IN_TARGET" for d in discs)
    assert any(d.type == "MISSING_IN_SOURCE" for d in discs)


def test_compare_pair_line_item_amount_mismatch():
    s = _invoice(inv_id="s", line_items=[_line(0, "Widget", quantity=Decimal("2"), line_total=Decimal("20"))])
    t = _invoice(inv_id="t", line_items=[_line(0, "Widget", quantity=Decimal("2"), line_total=Decimal("25"))])
    pair = cv.MatchedPair(source=s, target=t)
    discs = cv.compare_pair(pair, total_tolerance=Decimal("0.01"))
    line_total_discs = [d for d in discs if d.field == "line_total"]
    assert len(line_total_discs) == 1
    assert line_total_discs[0].line_order == 0


# --- determine_match_status ---------------------------------------------------


def test_match_status_no_match():
    assert cv.determine_match_status([], []) == "NO_MATCH"


def test_match_status_matched_zero_discrepancies():
    pair = cv.MatchedPair(source=_invoice(), target=_invoice())
    assert cv.determine_match_status([pair], [[]]) == "MATCHED"


def test_match_status_mismatch_every_pair_has_discrepancy():
    pair = cv.MatchedPair(source=_invoice(), target=_invoice())
    disc = cv.Discrepancy(
        invoice_number="x", type="VALUE_MISMATCH", field="total", line_order=None,
        source_value="1", target_value="2", diff="-1", severity="ERROR",
    )
    assert cv.determine_match_status([pair], [[disc]]) == "MISMATCH"


def test_match_status_partial_some_pairs_differ():
    pair1 = cv.MatchedPair(source=_invoice(), target=_invoice())
    pair2 = cv.MatchedPair(source=_invoice(), target=_invoice())
    disc = cv.Discrepancy(
        invoice_number="x", type="VALUE_MISMATCH", field="total", line_order=None,
        source_value="1", target_value="2", diff="-1", severity="ERROR",
    )
    assert cv.determine_match_status([pair1, pair2], [[disc], []]) == "PARTIAL"


def test_match_status_fuzzy_key_alone_does_not_count_as_a_real_discrepancy():
    pair = cv.MatchedPair(source=_invoice(), target=_invoice(), matched_by_fuzzy_key=True)
    fuzzy_disc = cv.Discrepancy(
        invoice_number="x", type="MATCHED_BY_FUZZY_KEY", field="invoice_number", line_order=None,
        source_value="a", target_value="b", diff=None, severity="INFO",
    )
    assert cv.determine_match_status([pair], [[fuzzy_disc]]) == "MATCHED"


# --- performance (SPEC §9: 300 vs 300 invoices under 2s, measured) ---------


def test_matching_and_comparison_completes_under_two_seconds_for_300_vs_300():
    source = []
    target = []
    for i in range(300):
        number = f"INV-{i:05d}"
        inv_date = date(2026, 1, 1) + timedelta(days=i % 60)
        items = [
            _line(
                j,
                f"Line item description number {j} for invoice {i}",
                Decimal(j + 1),
                Decimal("10"),
                Decimal((j + 1) * 10),
            )
            for j in range(5)
        ]
        source.append(
            _invoice(
                inv_id=f"s{i}", invoice_number=number, normalized_invoice_number=number.replace("-", ""),
                invoice_date=inv_date, total=Decimal(i * 10), line_items=items,
            )
        )
        # Half exact matches, half fuzzy/fallback to exercise every pass.
        target_number = number if i % 2 == 0 else number + "X"
        target.append(
            _invoice(
                inv_id=f"t{i}", invoice_number=target_number,
                normalized_invoice_number=target_number.replace("-", ""),
                invoice_date=inv_date, total=Decimal(i * 10), line_items=items,
            )
        )

    start = time.monotonic()
    pairs, us, ut = cv.match_invoices(source, target, date_tolerance_days=3, total_tolerance=Decimal("0.01"))
    for pair in pairs:
        cv.compare_pair(pair, total_tolerance=Decimal("0.01"))
    elapsed = time.monotonic() - start

    assert elapsed < 2.0, f"300x300 cross-verify took {elapsed:.2f}s, over SPEC's 2s budget"
    assert len(pairs) == 300  # every invoice matches, by number or by supplier+date+total fallback
