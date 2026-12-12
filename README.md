# FinPilot — Personal & Small-Business Money Automation Agent (₹ Indian Rupee edition)

FinPilot automates the five highest-friction personal and small-business money workflows using a local SQLite ledger, Python financial engines, a CLI, and a local FastAPI web dashboard:

1. **Expense Tracking & Receipt Categorization** — Parses CSV/Excel bank exports and PDF/image/text receipts, separates personal vs. business spending, assigns tax-deductibility rates, and learns from your manual corrections.
2. **Bank Statement Reconciliation & Anomaly Detection** — Matches bank debits to receipts and incoming wires to open invoices; flags receipt discrepancies, missing business receipts, duplicate charges, and vendor price spikes.
3. **Invoicing & Payment Follow-Ups** — Tracks invoice aging (`current`, `1-15d`, `16-30d`, `30d+`), auto-marks paid invoices from bank deposits, and drafts tone-calibrated follow-up emails.
4. **Budgeting & Cash-Flow Forecasting** — Monitors monthly category budgets and projects 30/60/90-day cash balances using historical flows, expected invoice collections, and tax set-asides.
5. **Tax Preparation & Audit Readiness** — Aggregates deductible business/personal expenses, estimates annual and quarterly tax reserves, lists missing receipts, and exports a Markdown + CSV tax packet.

## Quick Start

```powershell
# 1. Install dependencies (if not already synced)
uv sync --extra dev --python 3.13

# 2. Seed realistic personal + small-business demo data & run autopilot
uv run finpilot init-demo

# 3. Launch the local web dashboard (http://127.0.0.1:8000)
uv run finpilot serve
```

## Optional AI Upgrade (Gemini)

FinPilot works **100% locally without an API key** using deterministic rules and engines. To enable AI-powered natural-language Q&A, image receipt OCR, and LLM classification for unknown merchants, copy `.env.example` to `.env` and set `GEMINI_API_KEY`.

## CLI Commands

```powershell
uv run finpilot init-demo
uv run finpilot autopilot --statements sample_data/statements --receipts sample_data/receipts
uv run finpilot ingest statement path/to/bank.csv --account "Business Checking" --profile business
uv run finpilot ingest receipt path/to/receipt.pdf
uv run finpilot reconcile
uv run finpilot invoices
uv run finpilot forecast --profile business
uv run finpilot tax --export
uv run finpilot ask "How much tax should I set aside?"
uv run finpilot serve --port 8000
```

## Running Tests

```powershell
uv run pytest
```

## Indian Rupee (₹) Support

- All reports, briefings, invoice emails and the dashboard show amounts in **₹** with Indian digit grouping (e.g. `₹12,34,567.00`).
- The demo data is generated in rupees (converted from the original dollar demo at ₹95 per $1 — see `DEMO_USD_TO_INR` in `finpilot/demo_data.py`).
- Bank files and receipts can write amounts as `₹1,200.00`, `Rs. 1,200.00`, `INR 1200.00`, or plain `1200.00`; `Dr`/`Cr` suffixes work too.
- Common Indian merchants (Swiggy, Zomato, BigBasket, Jio, Airtel, IRCTC, IndiGo, Razorpay, ...) are recognised by the categorizer.
- Settings (in `.env`): `FINPILOT_CURRENCY_SYMBOL` (default `₹`) and `FINPILOT_RECEIPT_THRESHOLD` (default `5000`, receipts required at or above this amount).
- **Note:** the tax estimate is a flat-rate planning figure (`FINPILOT_TAX_RATE`, default 25%). It does **not** implement Indian income-tax slabs, GST, or advance-tax due dates — confirm real figures with a CA.
