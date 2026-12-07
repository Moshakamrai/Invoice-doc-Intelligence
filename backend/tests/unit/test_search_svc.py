"""Unit tests for services/search_svc.py's pure/mockable logic: RRF
fusion math and filter-SQL construction. The real multi-CTE query
(run_search) needs a live Postgres with pgvector/pg_trgm and real
indexed rows -- exercised via live smoke tests and the integration
suite, not here.
"""

from datetime import date
from decimal import Decimal

from app.services.search_svc import SearchFilters, build_filter_sql, rrf_score


def test_rrf_score_single_ranker_rank_one():
    # SPEC: RRF(d) = sum over rankers of 1 / (60 + rank_r(d))
    assert rrf_score([1]) == 1.0 / 61


def test_rrf_score_hand_computed_two_rankers():
    # keyword rank 2, semantic rank 5 -- the exact example SPEC's own UI
    # wording uses ("keyword #2, semantic #5").
    expected = 1.0 / (60 + 2) + 1.0 / (60 + 5)
    assert rrf_score([2, 5]) == expected


def test_rrf_score_only_one_ranker_found_the_document():
    # A page ranked by only one ranker still gets a score -- not zeroed
    # out or excluded just because the other ranker never saw it.
    assert rrf_score([10]) == 1.0 / 70


def test_rrf_score_better_rank_always_scores_higher():
    assert rrf_score([1]) > rrf_score([2])
    assert rrf_score([1, 1]) > rrf_score([1])


def test_rrf_score_custom_k():
    assert rrf_score([1], k=10) == 1.0 / 11


def test_build_filter_sql_no_filters_empty():
    sql, params = build_filter_sql(SearchFilters(), document_alias="d", invoice_alias="i")
    assert sql == ""
    assert params == {}


def test_build_filter_sql_document_level_filters():
    filters = SearchFilters(status="COMPLETED", file_kind="PDF")
    sql, params = build_filter_sql(filters, document_alias="d", invoice_alias=None)
    assert "d.status = :f_status" in sql
    assert "d.file_kind = :f_file_kind" in sql
    assert params == {"f_status": "COMPLETED", "f_file_kind": "PDF"}


def test_build_filter_sql_invoice_filters_skipped_when_no_invoice_alias():
    filters = SearchFilters(supplier="Acme", min_total=Decimal("10"))
    sql, params = build_filter_sql(filters, document_alias="d", invoice_alias=None)
    assert sql == ""
    assert params == {}


def test_build_filter_sql_invoice_level_filters():
    filters = SearchFilters(
        supplier="Acme",
        date_from=date(2026, 1, 1),
        date_to=date(2026, 12, 31),
        min_total=Decimal("10"),
        max_total=Decimal("1000"),
        requires_manual_review=True,
    )
    sql, params = build_filter_sql(filters, document_alias="d", invoice_alias="i")
    assert "i.supplier_name ILIKE :f_supplier" in sql
    assert "i.invoice_date >= :f_date_from" in sql
    assert "i.invoice_date <= :f_date_to" in sql
    assert "i.total >= :f_min_total" in sql
    assert "i.total <= :f_max_total" in sql
    assert "i.requires_manual_review = :f_review" in sql
    assert params["f_supplier"] == "%Acme%"
    assert params["f_min_total"] == Decimal("10")
    assert params["f_review"] is True


def test_build_filter_sql_combines_document_and_invoice_filters_with_and():
    filters = SearchFilters(status="COMPLETED", supplier="Acme")
    sql, params = build_filter_sql(filters, document_alias="d", invoice_alias="i")
    assert sql == " AND d.status = :f_status AND i.supplier_name ILIKE :f_supplier"
    assert params == {"f_status": "COMPLETED", "f_supplier": "%Acme%"}
