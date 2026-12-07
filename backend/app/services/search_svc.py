"""Hybrid search (SPEC §10): keyword (ts_rank_cd), semantic (pgvector
cosine distance), and fuzzy (pg_trgm similarity on invoice_number/
supplier_name) rankers fused with Reciprocal Rank Fusion, k=60.

Raw SQL throughout -- document_pages.search_tsv/embedding are
deliberately not ORM-mapped (see models.py's own comment), and the RRF
fusion itself is naturally expressed as the three-CTE shape SPEC gives
literally. Filters are applied *inside* each ranker CTE (SPEC's own
requirement, and the only way a filtered vector search still uses the
HNSW index via hnsw.iterative_scan).
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.services.embeddings import embed_texts

RRF_K = 60
KEYWORD_LIMIT = 50
SEMANTIC_LIMIT = 50
FUZZY_LIMIT = 20
FUZZY_MAX_QUERY_TOKENS = 5
FUZZY_SIMILARITY_THRESHOLD = 0.3

SEARCH_MODES = ("hybrid", "keyword", "semantic")


def rrf_score(ranks: list[int], *, k: int = RRF_K) -> float:
    """RRF(d) = sum over rankers of 1 / (k + rank_r(d)) -- SPEC §10's
    formula, pulled out as its own pure function purely so it has one
    thing to be unit-tested against; the SQL's `SUM(1.0 / (60 + r))`
    computes the identical formula directly on the DB side and is the
    one actually used by run_search."""
    return sum(1.0 / (k + r) for r in ranks)


@dataclass
class SearchFilters:
    supplier: str | None = None
    date_from: object | None = None  # date
    date_to: object | None = None  # date
    min_total: Decimal | None = None
    max_total: Decimal | None = None
    status: str | None = None
    requires_manual_review: bool | None = None
    file_kind: str | None = None


@dataclass
class SearchResultItem:
    document_id: uuid.UUID
    filename: str
    file_kind: str
    page_number: int
    invoice_id: uuid.UUID | None
    invoice_number: str | None
    supplier_name: str | None
    total: Decimal | None
    score: float
    ranks: dict[str, int]
    snippet: str | None


def build_filter_sql(
    filters: SearchFilters, *, document_alias: str, invoice_alias: str | None
) -> tuple[str, dict]:
    """Returns an `AND ...` fragment (empty string if no filters apply)
    plus bound params. `invoice_alias=None` means the CTE has no invoice
    join available yet (e.g. the keyword/semantic page-only CTEs) -- the
    supplier/total filters are applied later, after the page-to-invoice
    join in the final SELECT, for those cases."""
    clauses = []
    params: dict = {}

    if filters.status is not None:
        clauses.append(f"{document_alias}.status = :f_status")
        params["f_status"] = filters.status
    if filters.file_kind is not None:
        clauses.append(f"{document_alias}.file_kind = :f_file_kind")
        params["f_file_kind"] = filters.file_kind

    if invoice_alias is not None:
        if filters.supplier is not None:
            clauses.append(f"{invoice_alias}.supplier_name ILIKE :f_supplier")
            params["f_supplier"] = f"%{filters.supplier}%"
        if filters.date_from is not None:
            clauses.append(f"{invoice_alias}.invoice_date >= :f_date_from")
            params["f_date_from"] = filters.date_from
        if filters.date_to is not None:
            clauses.append(f"{invoice_alias}.invoice_date <= :f_date_to")
            params["f_date_to"] = filters.date_to
        if filters.min_total is not None:
            clauses.append(f"{invoice_alias}.total >= :f_min_total")
            params["f_min_total"] = filters.min_total
        if filters.max_total is not None:
            clauses.append(f"{invoice_alias}.total <= :f_max_total")
            params["f_max_total"] = filters.max_total
        if filters.requires_manual_review is not None:
            clauses.append(f"{invoice_alias}.requires_manual_review = :f_review")
            params["f_review"] = filters.requires_manual_review

    sql = (" AND " + " AND ".join(clauses)) if clauses else ""
    return sql, params


async def run_search(
    session: AsyncSession,
    *,
    query: str,
    mode: str,
    filters: SearchFilters,
    limit: int,
    offset: int,
    settings: Settings,
) -> list[SearchResultItem]:
    query = (query or "").strip()
    # Page-level CTEs (kw/sem) can only filter on document columns inside
    # themselves -- an invoice-level filter (supplier/date/total/review)
    # would require the page-to-invoice range join, which SPEC's own inner
    # ORDER BY + LIMIT shape (needed for the HNSW index) can't carry
    # cleanly. Applying those filters in the final SELECT instead, after
    # fusion, is the one place this plan departs from "filters strictly
    # inside every CTE" -- documented in PROGRESS.md, since the
    # alternative (joining invoices inside kw/sem) would apply the filter
    # before ranking a potentially wrong page, not after.
    doc_filter_sql, doc_filter_params = build_filter_sql(filters, document_alias="d", invoice_alias=None)
    final_filter_sql, final_filter_params = build_filter_sql(
        filters, document_alias="d", invoice_alias="i"
    )

    ctes: list[str] = []
    params: dict = dict(doc_filter_params)

    run_keyword = mode in ("hybrid", "keyword") and query != ""
    run_semantic = mode in ("hybrid", "semantic") and query != ""
    run_fuzzy = (
        mode == "hybrid"
        and query != ""
        and len(query.split()) <= FUZZY_MAX_QUERY_TOKENS
    )

    if run_keyword:
        ctes.append(f"""
        kw AS (
          SELECT id, ROW_NUMBER() OVER (ORDER BY rank DESC) AS r FROM (
            SELECT p.id, ts_rank_cd(p.search_tsv, q) AS rank
            FROM document_pages p
            JOIN documents d ON d.id = p.document_id
            , websearch_to_tsquery('english', :query) q
            WHERE p.search_tsv @@ q {doc_filter_sql}
            ORDER BY rank DESC LIMIT {KEYWORD_LIMIT}) k
        )""")
        params["query"] = query

    if run_semantic:
        outcome = embed_texts([query], settings)
        qvec = outcome.vectors[0]
        if qvec is not None:
            ctes.append(f"""
            sem AS (
              SELECT id, ROW_NUMBER() OVER (ORDER BY dist) AS r FROM (
                SELECT p.id, p.embedding <=> CAST(:qvec AS vector(384)) AS dist
                FROM document_pages p
                JOIN documents d ON d.id = p.document_id
                WHERE p.embedding IS NOT NULL {doc_filter_sql}
                ORDER BY p.embedding <=> CAST(:qvec AS vector(384)) LIMIT {SEMANTIC_LIMIT}) s
            )""")
            params["qvec"] = "[" + ",".join(str(x) for x in qvec) + "]"
        else:
            run_semantic = False

    if run_fuzzy:
        # A page can map to several invoice segments (e.g. a spreadsheet
        # with many invoices all sourced from "page 1") -- GROUP BY p.id
        # collapses that fan-out to one best-similarity row per page
        # *before* ranking, so `fuzzy` never has two rows for the same
        # page id (which would break the final SELECT's scalar
        # correlated subquery per ranker).
        ctes.append(f"""
        fuzzy AS (
          SELECT f.id, ROW_NUMBER() OVER (ORDER BY sim DESC) AS r FROM (
            SELECT p.id,
                   MAX(GREATEST(
                       similarity(COALESCE(i.invoice_number, ''), :query),
                       similarity(COALESCE(i.supplier_name, ''), :query)
                   )) AS sim
            FROM extracted_invoices i
            JOIN documents d ON d.id = i.document_id
            JOIN document_pages p
              ON p.document_id = i.document_id
             AND p.page_number BETWEEN i.source_page_start AND i.source_page_end
            WHERE (
                similarity(COALESCE(i.invoice_number, ''), :query) >= {FUZZY_SIMILARITY_THRESHOLD}
                OR similarity(COALESCE(i.supplier_name, ''), :query) >= {FUZZY_SIMILARITY_THRESHOLD}
            ) {doc_filter_sql}
            GROUP BY p.id
            ORDER BY sim DESC LIMIT {FUZZY_LIMIT}) f
        )""")
        params["query"] = query

    if not ctes:
        return []

    active_ctes = [
        name
        for name, active in (("kw", run_keyword), ("sem", run_semantic), ("fuzzy", run_fuzzy))
        if active
    ]
    union_parts = [f"SELECT id, r FROM {name}" for name in active_ctes]

    ranker_name_by_cte = {"kw": "keyword", "sem": "semantic", "fuzzy": "fuzzy"}
    per_ranker_rank_json = ", ".join(
        f"'{ranker_name_by_cte[c]}', (SELECT r FROM {c} WHERE {c}.id = fused.id)" for c in active_ctes
    )

    sql = f"""
    WITH {",".join(ctes)},
    fused AS (
      SELECT id, SUM(1.0 / ({RRF_K} + r)) AS score
      FROM ({" UNION ALL ".join(union_parts)}) x
      GROUP BY id
    )
    SELECT
      d.id AS document_id, d.filename, d.file_kind,
      p.page_number, p.raw_text,
      i.id AS invoice_id, i.invoice_number, i.supplier_name, i.total,
      fused.score,
      jsonb_build_object({per_ranker_rank_json}) AS ranks
    FROM fused
    JOIN document_pages p ON p.id = fused.id
    JOIN documents d ON d.id = p.document_id
    LEFT JOIN LATERAL (
      SELECT i.*
      FROM extracted_invoices i
      WHERE i.document_id = p.document_id
        AND p.page_number BETWEEN i.source_page_start AND i.source_page_end
      ORDER BY i.segment_index
      LIMIT 1
    ) i ON true
    WHERE 1=1 {final_filter_sql}
    ORDER BY fused.score DESC
    LIMIT :limit OFFSET :offset
    """
    params.update(final_filter_params)
    params["limit"] = limit
    params["offset"] = offset

    await session.execute(text("SET LOCAL hnsw.ef_search = 100"))
    await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
    result = await session.execute(text(sql), params)
    rows = result.mappings().all()

    items: list[SearchResultItem] = []
    for row in rows:
        snippet = None
        if row["raw_text"]:
            snippet = row["raw_text"][:240]
        items.append(
            SearchResultItem(
                document_id=row["document_id"],
                filename=row["filename"],
                file_kind=row["file_kind"],
                page_number=row["page_number"],
                invoice_id=row["invoice_id"],
                invoice_number=row["invoice_number"],
                supplier_name=row["supplier_name"],
                total=row["total"],
                score=float(row["score"]),
                ranks={k: int(v) for k, v in row["ranks"].items() if v is not None},
                snippet=snippet,
            )
        )
    return items
