"""Unit tests for extraction/llm.py's build_prompt_input (SPEC §6.3):
[[PAGE n]] marker placement, reading-order concatenation, truncation at
the token-cap boundary.
"""

from dataclasses import dataclass

from app.services.extraction.llm import build_prompt_input


@dataclass
class FakePage:
    page_number: int
    raw_text: str


def test_single_page_gets_page_marker():
    pages = [FakePage(1, "Invoice content here")]
    result = build_prompt_input(pages, max_tokens=1000)
    assert result == "[[PAGE 1]]\nInvoice content here"


def test_multiple_pages_in_reading_order_with_markers():
    pages = [FakePage(1, "First page text"), FakePage(2, "Second page text")]
    result = build_prompt_input(pages, max_tokens=1000)
    assert "[[PAGE 1]]\nFirst page text" in result
    assert "[[PAGE 2]]\nSecond page text" in result
    assert result.index("[[PAGE 1]]") < result.index("[[PAGE 2]]")


def test_truncation_keeps_in_order_content_up_to_cap():
    long_text = "word " * 2000  # comfortably over any small token cap
    pages = [FakePage(1, long_text)]
    result = build_prompt_input(pages, max_tokens=10)
    # 10 tokens * 3.5 chars/token estimate = 35 chars max.
    assert len(result) <= 35 + len("[[PAGE 1]]\n")


def test_truncation_drops_pages_beyond_the_cap_entirely():
    pages = [FakePage(1, "x" * 50), FakePage(2, "this page should not appear at all")]
    result = build_prompt_input(pages, max_tokens=10)
    assert "this page should not appear" not in result


def test_empty_raw_text_still_gets_a_marker():
    pages = [FakePage(1, "")]
    result = build_prompt_input(pages, max_tokens=1000)
    assert result == "[[PAGE 1]]\n"


def test_none_raw_text_treated_as_empty():
    pages = [FakePage(1, None)]
    result = build_prompt_input(pages, max_tokens=1000)
    assert result == "[[PAGE 1]]\n"
