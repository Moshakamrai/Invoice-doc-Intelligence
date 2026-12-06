"""Internal extraction-pipeline contract (SPEC §6.1). This is the first of
three distinct layers this codebase uses for invoice data -- do not
conflate them:

1. **This module**: the heuristic/LLM extractor's raw output, before
   grounding or merge. String-typed per SPEC's own schema (amounts as
   plain decimal strings, dates as ISO strings) so it works unchanged
   with strict structured-output LLM calls in M6.
2. **merge/grounding internal result** (extraction/merge.py): per-field
   confidence, method, and grounding status layered on top of (1).
3. **Persisted DB row / API response**: `ExtractedInvoice` ORM model and
   `backend/app/schemas.py`'s REST schemas, with typed `Decimal`/`date`
   fields and `field_metadata` JSONB holding (2)'s detail.

`backend/app/schemas.py` is explicitly scoped (see its own docstring) to
REST request/response models only -- this module is an internal pipeline
contract, not an API shape, so it lives under extraction/ instead.
"""

from pydantic import BaseModel, ConfigDict


class Field(BaseModel):
    value: str | None  # normalized: ISO date, plain decimal "1234.50", ISO 4217 code
    evidence: str | None  # exact substring copied from the source text
    page: int | None


class LineItemOut(BaseModel):
    description: str | None
    quantity: str | None
    unit_price: str | None
    line_total: str | None
    evidence_row: str | None  # the source line/row this item came from
    page: int | None


class InvoiceExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_number: Field
    invoice_date: Field
    supplier_name: Field
    customer_name: Field
    currency: Field
    subtotal: Field
    tax: Field
    total: Field
    line_items: list[LineItemOut]


class HeaderMapping(BaseModel):
    """SPEC §7's LLM column-mapping fallback output: for each fixed target
    field, which header-row cell text it corresponds to (or null if none
    of the sample columns represent that field -- the LLM maps names, it
    never invents a mapping). Explicit named fields (matching
    InvoiceExtraction's own style) rather than a loose dict, so
    llm.py's generic `.model_json_schema()` call produces a real strict
    schema instead of an open-ended `dict` schema that would defeat the
    point of strict mode."""

    model_config = ConfigDict(extra="forbid")

    invoice_number: str | None
    invoice_date: str | None
    supplier_name: str | None
    customer_name: str | None
    currency: str | None
    subtotal: str | None
    tax: str | None
    total: str | None
    description: str | None
    quantity: str | None
    unit_price: str | None
    line_total: str | None
