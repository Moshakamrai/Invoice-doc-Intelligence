"""Ground-truth schema for the evaluation dataset.

Written and validated *before* any file is rendered (SPEC §17: "ground
truth first"). The generator builds one of these per invoice, then
derives the rendered file(s) from it — so the file and its label can
never disagree about what the correct answer is.
"""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

TemplateId = Literal["A", "B", "C", "D", "E"]
Split = Literal["dev", "test"]
Variant = Literal["digital", "scanned"]
FileFormat = Literal["pdf", "png", "jpg", "tiff"]

EdgeCase = Literal[
    "missing_tax",
    "missing_customer",
    "missing_invoice_number",
    "multi_page_line_items",
    "credit_note",
    "eu_number_format",
    "prompt_injection",
]

PlantedError = Literal[
    "LINE_ITEM_MATH_MISMATCH",
    "SUBTOTAL_MISMATCH",
    "TOTAL_MISMATCH",
    "DUPLICATE_INVOICE",
]


class LineItemLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str
    quantity: Decimal
    unit_price: Decimal
    line_total: Decimal


class InvoiceLabel(BaseModel):
    """One ground-truth invoice record. `None` means "the document does
    not state this value" — the same convention the product itself uses
    (SPEC §6.4: grounded or null, nothing invented)."""

    model_config = ConfigDict(extra="forbid")

    # Identity for traceability back to the exact rendered file.
    record_id: str
    template_id: TemplateId
    split: Split
    variant: Variant
    file_format: FileFormat
    relative_path: str

    # Fields mirroring SPEC §6.1's InvoiceExtraction.
    invoice_number: str | None
    invoice_date: str | None  # ISO 8601 (YYYY-MM-DD), matching the product's convention
    supplier_name: str | None
    customer_name: str | None
    currency: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    line_items: list[LineItemLabel]

    # Generator metadata used only for scoring, never part of "the document".
    edge_case: EdgeCase | None = None
    planted_errors: list[PlantedError] = []
    page_count: int = 1

    @model_validator(mode="after")
    def _line_items_have_positive_quantity(self) -> "InvoiceLabel":
        for item in self.line_items:
            if item.quantity <= 0:
                raise ValueError(f"line item quantity must be positive, got {item.quantity}")
        return self


class SpreadsheetInvoiceLabel(BaseModel):
    """Ground truth for one invoice represented as spreadsheet rows
    rather than a page/bbox (SPEC §7: cell location is {sheet, row, col})."""

    model_config = ConfigDict(extra="forbid")

    record_id: str
    relative_path: str
    sheet_name: str
    invoice_number: str | None
    invoice_date: str | None
    supplier_name: str | None
    customer_name: str | None
    currency: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    line_items: list[LineItemLabel]
    planted_errors: list[PlantedError] = []


class CorruptFileLabel(BaseModel):
    """One file in the corrupt/edge set, and the failure the gatekeeper
    (M3) is expected to report for it."""

    model_config = ConfigDict(extra="forbid")

    relative_path: str
    expected_status: Literal["CORRUPTED", "FAILED"]
    reason: str


class DatasetLabels(BaseModel):
    """The full labels.json contents."""

    model_config = ConfigDict(extra="forbid")

    seed: int
    small: bool
    invoices: list[InvoiceLabel]
    spreadsheet_invoices: list[SpreadsheetInvoiceLabel]
    corrupt_files: list[CorruptFileLabel]
