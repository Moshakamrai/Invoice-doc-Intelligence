"""Unit tests for services/layout.py's group_words_into_lines (SPEC
§4.5). Fixture coordinates in the column-bleed tests are taken directly
from a real two-column invoice PDF's own word bboxes (normalized to
0..1), not synthetic guesses -- confirmed live against the actual
document before writing these tests.
"""

from app.services.layout import WordBox, group_words_into_lines, join_lines_to_text


def test_ordinary_prose_line_still_merges_with_no_gap_limit():
    words = [
        WordBox(text="Hello", bbox=(0.1, 0.0, 0.2, 0.1)),
        WordBox(text="World", bbox=(0.21, 0.0, 0.31, 0.1)),
    ]
    lines = group_words_into_lines(words)
    assert len(lines) == 1
    assert join_lines_to_text(lines) == "Hello World"


def test_wide_table_row_still_merges_with_no_gap_limit():
    # Table cells can legitimately be far apart in x on the same row --
    # the default (no limit) must not split these, since heuristic.py's
    # line-item row grouping relies on exactly this behavior.
    words = [
        WordBox(text="Description", bbox=(0.05, 0.40, 0.30, 0.43)),
        WordBox(text="Amount", bbox=(0.65, 0.40, 0.75, 0.43)),
    ]
    lines = group_words_into_lines(words)
    assert len(lines) == 1


def test_two_unrelated_columns_split_with_gap_limit():
    # Real measured coordinates: "MERIDIAN LOGISTICS & SUPPLY" (left
    # column, supplier header) and "INVOICE #INV-2026-0915" (right
    # column) -- vertically overlap but are two unrelated page regions.
    words = [
        WordBox(text="MERIDIAN", bbox=(0.0679, 0.0258, 0.2383, 0.0496)),
        WordBox(text="LOGISTICS", bbox=(0.2489, 0.0258, 0.4338, 0.0496)),
        WordBox(text="&", bbox=(0.4444, 0.0258, 0.4686, 0.0496)),
        WordBox(text="SUPPLY", bbox=(0.4792, 0.0258, 0.6119, 0.0496)),
        WordBox(text="INVOICE", bbox=(0.7198, 0.0294, 0.7882, 0.0413)),
        WordBox(text="#INV-2026-0915", bbox=(0.7929, 0.0294, 0.9157, 0.0413)),
    ]
    lines = group_words_into_lines(words, max_horizontal_gap_in_word_heights=2.5)
    assert len(lines) == 2
    texts = {join_lines_to_text([line]) for line in lines}
    assert texts == {"MERIDIAN LOGISTICS & SUPPLY", "INVOICE #INV-2026-0915"}


def test_wide_table_row_splits_when_gap_limit_is_set():
    # The same wide table-row gap from the no-limit test above DOES
    # split once a real gap limit is applied -- confirms the limit is
    # the reason the no-limit case doesn't split, not some other
    # difference between the two fixtures.
    words = [
        WordBox(text="Description", bbox=(0.05, 0.40, 0.30, 0.43)),
        WordBox(text="Amount", bbox=(0.65, 0.40, 0.75, 0.43)),
    ]
    lines = group_words_into_lines(words, max_horizontal_gap_in_word_heights=2.5)
    assert len(lines) == 2


def test_word_sorted_into_line_from_the_left_is_still_gap_checked():
    # Reproduces the exact ordering bug found live: the outer loop sorts
    # by (y, x), so a right-column word with a marginally smaller y1 can
    # be visited and placed into a line BEFORE a left-column word on the
    # same visual row. Checking only the line's rightmost word's gap
    # (instead of its nearest word in either direction) then measures a
    # meaningless negative "gap" for the late-arriving left word and
    # always accepts it. Real coordinates: "Invoice Date: December 06,
    # 2026" (right column, slightly smaller y1) and the full address
    # line "920 Commerce Way, Building B, Newark, NJ 07102" (left
    # column, slightly larger y1, genuinely one continuous line of its
    # own) -- the two columns must split, but the address line's own
    # words must still merge with each other (ordinary prose gaps).
    words = [
        WordBox(text="Invoice", bbox=(0.6954, 0.0598, 0.7456, 0.0711)),
        WordBox(text="Date:", bbox=(0.7500, 0.0598, 0.7874, 0.0711)),
        WordBox(text="December", bbox=(0.7919, 0.0598, 0.8655, 0.0711)),
        WordBox(text="920", bbox=(0.0679, 0.0610, 0.0945, 0.0723)),
        WordBox(text="Commerce", bbox=(0.0990, 0.0610, 0.1770, 0.0723)),
        WordBox(text="Way,", bbox=(0.1814, 0.0610, 0.2157, 0.0723)),
        WordBox(text="Building", bbox=(0.2201, 0.0610, 0.2769, 0.0723)),
        WordBox(text="B", bbox=(0.2813, 0.0610, 0.2920, 0.0723)),
        WordBox(text="Newark,", bbox=(0.3064, 0.0610, 0.3646, 0.0723)),
        WordBox(text="NJ", bbox=(0.3690, 0.0610, 0.3885, 0.0723)),
        WordBox(text="07102", bbox=(0.3929, 0.0610, 0.4373, 0.0723)),
    ]
    lines = group_words_into_lines(words, max_horizontal_gap_in_word_heights=2.5)
    assert len(lines) == 2
    texts = {join_lines_to_text([line]) for line in lines}
    assert texts == {
        "Invoice Date: December",
        "920 Commerce Way, Building B Newark, NJ 07102",
    }


def test_empty_input_returns_no_lines():
    assert group_words_into_lines([]) == []
