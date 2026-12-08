# Evaluation report

Generated: 2026-12-08T01:27:02.491753+00:00

## Run metadata

- Git commit: `7e1a0d7bf1e8d78ca3b599187fe1e820110b7ccd`
- Hardware: Windows-11-10.0.26200-SP0
- CPU worker concurrency: 2

## LLM_PROVIDER as configured on the running stack

- Documents processed: 23
- Document success rate: 0.6521739130434783
- Hallucination rate: 0.3333333333333333 (target 0)
- Invoice-level exact match: 0.0

### Field accuracy

| Field | Accuracy |
|---|---|
| invoice_number | 0.2857 |
| invoice_date | 0.4286 |
| supplier_name | 0.1429 |
| customer_name | 0.3571 |
| currency | 0.0000 |
| subtotal | 0.7857 |
| tax | 0.7143 |
| total | 0.6429 |

### Line items

Precision: 1.0, Recall: 0.02564102564102564, F1: 0.05

### Validation rules (precision / recall / F1)

| Rule | Precision | Recall | F1 |
|---|---|---|---|
| MISSING_OPTIONAL_FIELD | 0.0 | None | None |
| CURRENCY_UNKNOWN | 0.0 | None | None |
| MISSING_REQUIRED_FIELD | 0.0 | None | None |
| TOTAL_MISMATCH | 0.0 | None | None |
| SUBTOTAL_MISMATCH | 0.0 | None | None |
| UNGROUNDED_VALUE | 0.0 | None | None |
| TAX_RATE_ANOMALY | 0.0 | None | None |
| DUPLICATE_INVOICE | 0.0 | None | None |
| LINE_ITEM_MATH_MISMATCH | None | 0.0 | None |

### Performance (ms/page by tier)

| Tier | p50 | p95 |
|---|---|---|
| digital | 10671.999999998661 | 10671.999999998661 |
| scanned | 10671.999999998661 | 10671.999999998661 |
| bundle_1000_page | 685.3999999996935 | 685.3999999996935 |

### Bundle segmentation boundaries

Precision: 0.8571428571428571, Recall: 0.75

### Bundle cross-verify discrepancy recall

Recall: 1.0, False positives: 10

### Corrupt-set correct-rejection rate: 0.8750

### Cost

(Pulled from GET /api/stats, a running aggregate over every document the backend has ever ingested -- not scoped to just this benchmark run's documents.)

- Total LLM cost (all time): $0.000000
- Total LLM calls (all time): 0
- Documents resolved without LLM (all time): 31 / 31

## Failure analysis: worst cases

- {'document_id': '0511b82f-af2c-4a0f-9ca4-bff537f9557b', 'record_id': 'inv_0'}
- {'document_id': 'db491194-e3cc-4e4f-a597-17ca87521a8d', 'record_id': 'inv_1'}
- {'document_id': '0491c7db-0749-422c-93ef-8e8d7bb8423d', 'record_id': 'inv_2'}
- {'document_id': '489542aa-3424-4201-8303-d4b19b283c92', 'record_id': 'inv_3'}
- {'document_id': '3a6b2487-17ed-4b9b-aca2-1dc085fab7ad', 'record_id': 'inv_4'}
