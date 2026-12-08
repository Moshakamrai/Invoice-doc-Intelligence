"""Pure comparison/scoring logic for run_benchmark.py (SPEC §17's
Metrics section). No HTTP, no filesystem, no live stack -- every
function here takes already-fetched dicts/labels and returns a score,
so this module is fully unit-testable against constructed fixtures.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from rapidfuzz import fuzz

HEADER_FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "currency",
    "subtotal",
    "tax",
    "total",
)
AMOUNT_FIELDS = ("subtotal", "tax", "total")
STRING_FUZZY_THRESHOLD = 95.0


def _as_decimal(value) -> Decimal | None:
    """Both ground-truth labels and API responses print amounts as
    as-displayed strings (e.g. "1,234.50") -- strip thousands-separator
    commas before parsing, the same lesson M14 learned the hard way in
    the product's own grounding/persist code (a bare Decimal() raises
    InvalidOperation on the comma, silently making every amount >= 1000
    compare as a mismatch instead of actually comparing it)."""
    if value is None:
        return None
    try:
        return Decimal(str(value).replace(",", ""))
    except InvalidOperation:
        return None


def values_match(field_name: str, expected, actual) -> bool:
    """SPEC §17: amounts equal as Decimal, strings fuzzy-ratio >= 95,
    everything else normalized exact match. Both None counts as a
    match (the field is correctly absent on both sides)."""
    if expected is None and actual is None:
        return True
    if expected is None or actual is None:
        return False
    if field_name in AMOUNT_FIELDS:
        expected_dec, actual_dec = _as_decimal(expected), _as_decimal(actual)
        return expected_dec is not None and actual_dec is not None and expected_dec == actual_dec
    if isinstance(expected, str) and isinstance(actual, str):
        if expected == actual:
            return True
        return fuzz.ratio(expected, actual) >= STRING_FUZZY_THRESHOLD
    return expected == actual


@dataclass
class FieldAccuracyResult:
    field_totals: dict[str, int] = field(default_factory=dict)
    field_correct: dict[str, int] = field(default_factory=dict)
    hallucination_opportunities: int = 0  # ground-truth-null fields seen
    hallucinations: int = 0  # ground-truth-null fields the system filled in

    def record(self, field_name: str, expected, actual) -> None:
        self.field_totals[field_name] = self.field_totals.get(field_name, 0) + 1
        if values_match(field_name, expected, actual):
            self.field_correct[field_name] = self.field_correct.get(field_name, 0) + 1
        if expected is None:
            self.hallucination_opportunities += 1
            if actual is not None:
                self.hallucinations += 1

    def accuracy_per_field(self) -> dict[str, float]:
        return {
            name: self.field_correct.get(name, 0) / total
            for name, total in self.field_totals.items()
            if total > 0
        }

    def hallucination_rate(self) -> float | None:
        if self.hallucination_opportunities == 0:
            return None
        return self.hallucinations / self.hallucination_opportunities


def score_invoice_fields(ground_truth: dict, actual: dict, result: FieldAccuracyResult) -> bool:
    """Scores one invoice's header fields into `result` (mutated in
    place, so callers can accumulate across many invoices/tiers/splits
    before computing aggregates). Returns True if every field matched
    (SPEC's "invoice-level exact match")."""
    all_correct = True
    for field_name in HEADER_FIELDS:
        expected = ground_truth.get(field_name)
        got = actual.get(field_name)
        result.record(field_name, expected, got)
        if not values_match(field_name, expected, got):
            all_correct = False
    return all_correct


@dataclass
class PrecisionRecall:
    true_positives: int = 0
    false_positives: int = 0
    false_negatives: int = 0

    def precision(self) -> float | None:
        denom = self.true_positives + self.false_positives
        return self.true_positives / denom if denom > 0 else None

    def recall(self) -> float | None:
        denom = self.true_positives + self.false_negatives
        return self.true_positives / denom if denom > 0 else None

    def f1(self) -> float | None:
        p, r = self.precision(), self.recall()
        if p is None or r is None or (p + r) == 0:
            return None
        return 2 * p * r / (p + r)


def _line_item_key(item: dict) -> tuple:
    """Line items have no stable ID on either side -- matched by
    position after sorting on (description, line_total), the same
    "best-effort stable ordering" a human reviewer would use since
    there's no natural primary key for a line item."""
    return (item.get("description") or "", str(item.get("line_total") or ""))


def score_line_items(expected_items: list[dict], actual_items: list[dict]) -> PrecisionRecall:
    pr = PrecisionRecall()
    expected_sorted = sorted(expected_items, key=_line_item_key)
    actual_sorted = sorted(actual_items, key=_line_item_key)
    matched_actual_indices: set[int] = set()

    for expected_item in expected_sorted:
        match_index = None
        for i, actual_item in enumerate(actual_sorted):
            if i in matched_actual_indices:
                continue
            if values_match("line_total", expected_item.get("line_total"), actual_item.get("line_total")):
                match_index = i
                break
        if match_index is not None:
            matched_actual_indices.add(match_index)
            pr.true_positives += 1
        else:
            pr.false_negatives += 1

    pr.false_positives = len(actual_sorted) - len(matched_actual_indices)
    return pr


def score_validation_rule(
    expected_rule_codes: set[str], actual_rule_codes: set[str], rule_code: str
) -> tuple[bool, bool, bool]:
    """Returns (true_positive, false_positive, false_negative) for one
    rule code on one document -- callers accumulate these into a
    PrecisionRecall per rule across the whole run."""
    expected = rule_code in expected_rule_codes
    actual = rule_code in actual_rule_codes
    return (expected and actual, (not expected) and actual, expected and (not actual))


def score_segmentation_boundaries(
    expected_ranges: list[tuple[int, int]], actual_ranges: list[tuple[int, int]]
) -> PrecisionRecall:
    """A predicted (start, end) range counts as a true positive only if
    it exactly matches a ground-truth range -- SPEC asks for boundary
    precision/recall, not a partial-overlap credit scheme."""
    pr = PrecisionRecall()
    expected_set = set(expected_ranges)
    actual_set = set(actual_ranges)
    pr.true_positives = len(expected_set & actual_set)
    pr.false_positives = len(actual_set - expected_set)
    pr.false_negatives = len(expected_set - actual_set)
    return pr


def score_cross_verify_discrepancies(
    expected_invoice_numbers: set[str], reported_discrepancies: list[dict]
) -> PrecisionRecall:
    """Recall of planted ledger discrepancies, and false positives among
    everything the cross-verify run actually reported."""
    pr = PrecisionRecall()
    reported_numbers = {d.get("invoice_number") for d in reported_discrepancies if d.get("invoice_number")}
    pr.true_positives = len(expected_invoice_numbers & reported_numbers)
    pr.false_negatives = len(expected_invoice_numbers - reported_numbers)
    pr.false_positives = len(reported_numbers - expected_invoice_numbers)
    return pr


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile -- no numpy dependency needed for this,
    and avoids any ambiguity about interpolation method for a report
    whose numbers must be easy to defend in an interview."""
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1))))
    return ordered[index]
