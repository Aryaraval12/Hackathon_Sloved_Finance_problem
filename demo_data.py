"""Realistic demo dataset generator for personal + small-business testing."""

from __future__ import annotations

import csv
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook

from finpilot.config import Settings
from finpilot.db import ensure_account, get_conn, init_db, utc_now_iso

# The demo numbers below were written in US dollars; they are converted to rupees
# at this rate when the demo files are generated (approx. market rate, Dec 2026).
DEMO_USD_TO_INR = 95.0


def _inr(usd: float) -> float:
    return round(float(usd) * DEMO_USD_TO_INR, 2)


def _inr_str(usd_text: str) -> str:
    """Convert a demo amount string ('' stays empty) to a rupee amount string."""
    return f"{_inr(float(usd_text)):.2f}" if usd_text != "" else ""


def _rs(usd: float) -> str:
    """Amount as printed on a receipt, e.g. 'Rs. 12,198.00' (ASCII so PDFs render)."""
    return f"Rs. {_inr(usd):,.2f}"


def _write_simple_pdf(path: Path, lines: list[str]) -> None:
    """Create a minimal standards-compliant single-page PDF with extractable text."""
    escaped = []
    y = 750
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        escaped.append(f"BT /F1 11 Tf 50 {y} Td ({safe}) Tj ET")
        y -= 18
    stream_data = "\n".join(escaped).encode("latin-1", errors="replace")

    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream_data)} >>\nstream\n".encode("ascii")
        + stream_data
        + b"\nendstream\nendobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)
    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    path.write_bytes(bytes(pdf))


def seed_demo_workspace(settings: Settings, reset: bool = True) -> dict[str, Any]:
    """Generate sample CSV/Excel statements, PDF/text receipts, invoices, and budgets."""
    init_db(settings.db_path)
    if reset:
        with get_conn(settings.db_path) as conn:
            for table in (
                "agent_runs",
                "transactions",
                "receipts",
                "invoices",
                "budgets",
                "merchant_rules",
                "accounts",
            ):
                conn.execute(f"DELETE FROM {table}")

    sample_dir = settings.base_dir / "sample_data"
    stmt_dir = sample_dir / "statements"
    rec_dir = sample_dir / "receipts"
    stmt_dir.mkdir(parents=True, exist_ok=True)
    rec_dir.mkdir(parents=True, exist_ok=True)

    today = date.today()
    m1 = (today.replace(day=1) - timedelta(days=40)).replace(day=1)
    m2 = (today.replace(day=1) - timedelta(days=10)).replace(day=1)
    m3 = today.replace(day=1)

    def d(base: date, day_num: int) -> str:
        return base.replace(day=min(day_num, 28)).isoformat()

    # 1. Business Checking CSV statement (includes client deposits, cloud spike, duplicate charge)
    biz_csv = stmt_dir / "business_checking.csv"
    biz_rows = [
        ["Date", "Description", "Amount", "Account", "Profile"],
        [d(m1, 3), "STRIPE PAYOUT ACME STUDIO INV-1041", "4800.00", "Business Checking", "business"],
        [d(m1, 5), "AMAZON WEB SERVICES CLOUD", "-145.00", "Business Checking", "business"],
        [d(m1, 8), "FIGMA PRO SUBSCRIPTION", "-45.00", "Business Checking", "business"],
        [d(m1, 12), "STAPLES OFFICE SUPPLIES #412", "-128.40", "Business Checking", "business"],
        [d(m1, 18), "CLIENT LUNCH BLUE BOTTLE", "-64.00", "Business Checking", "business"],
        [d(m2, 2), "STRIPE PAYOUT NORTHSTAR LABS INV-1042", "3600.00", "Business Checking", "business"],
        [d(m2, 5), "AMAZON WEB SERVICES CLOUD", "-152.00", "Business Checking", "business"],
        [d(m2, 8), "FIGMA PRO SUBSCRIPTION", "-45.00", "Business Checking", "business"],
        [d(m2, 14), "DELTA AIR LINES CLIENT TRIP", "-412.80", "Business Checking", "business"],
        [d(m2, 20), "CONTRACTOR PAYMENT JASON DEV", "-950.00", "Business Checking", "business"],
        [d(m3, 3), "NORTHBOUND HEALTH WIRE INV-1043", "2750.00", "Business Checking", "business"],
        [d(m3, 5), "AMAZON WEB SERVICES CLOUD", "-268.00", "Business Checking", "business"],  # price spike!
        [d(m3, 8), "FIGMA PRO SUBSCRIPTION", "-45.00", "Business Checking", "business"],
        [d(m3, 8), "FIGMA PRO SUBSCRIPTION", "-45.00", "Business Checking", "business"],  # duplicate!
        [d(m3, 10), "APPLE STORE BUSINESS ADAPTER", "-89.00", "Business Checking", "business"],  # missing receipt!
    ]
    biz_rows = [biz_rows[0]] + [[r[0], r[1], _inr_str(r[2]), r[3], r[4]] for r in biz_rows[1:]]
    with biz_csv.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(biz_rows)

    # 2. Personal Checking + Card Excel statement (.xlsx)
    pers_xlsx = stmt_dir / "personal_card_export.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Transactions"
    ws.append(["Transaction Date", "Narration", "Debit", "Credit", "Account", "Profile"])
    pers_rows = [
        [d(m1, 1), "OWNER DRAW TRANSFER FROM BIZ", "", "3200.00", "Personal Checking", "personal"],
        [d(m1, 2), "APARTMENT RENT PAYMENT", "1850.00", "", "Personal Checking", "personal"],
        [d(m1, 7), "WHOLE FOODS MARKET", "168.50", "", "Personal Card", "personal"],
        [d(m1, 15), "NETFLIX STREAMING", "22.99", "", "Personal Card", "personal"],
        [d(m1, 22), "CONED ELECTRIC BILL", "112.00", "", "Personal Checking", "personal"],
        [d(m2, 1), "OWNER DRAW TRANSFER FROM BIZ", "", "3200.00", "Personal Checking", "personal"],
        [d(m2, 2), "APARTMENT RENT PAYMENT", "1850.00", "", "Personal Checking", "personal"],
        [d(m2, 9), "TRADER JOES GROCERY", "142.30", "", "Personal Card", "personal"],
        [d(m2, 16), "CHIPOTLE ONLINE ORDER", "34.75", "", "Personal Card", "personal"],
        [d(m2, 23), "CVS PHARMACY", "58.20", "", "Personal Card", "personal"],
        [d(m3, 1), "SALARY PAYROLL DEPOSIT", "", "3400.00", "Personal Checking", "personal"],
        [d(m3, 2), "APARTMENT RENT PAYMENT", "1850.00", "", "Personal Checking", "personal"],
        [d(m3, 6), "WHOLE FOODS MARKET", "215.40", "", "Personal Card", "personal"],
        [d(m3, 9), "DOORDASH DINNER", "62.80", "", "Personal Card", "personal"],
        [d(m3, 11), "WIKIMEDIA CHARITABLE DONATION", "75.00", "", "Personal Card", "personal"],
    ]
    for r in pers_rows:
        ws.append([r[0], r[1], _inr_str(r[2]), _inr_str(r[3]), r[4], r[5]])
    wb.save(pers_xlsx)
    wb.close()

    # 3. Sample PDF and text receipts (including one with a slight discrepancy!)
    _write_simple_pdf(
        rec_dir / "staples_receipt.pdf",
        [
            "Merchant: Staples Office Supplies",
            f"Date: {d(m1, 12)}",
            f"Printer Toner & Paper   {_rs(118.00)}",
            f"Tax                     {_rs(10.40)}",
            f"Total: {_rs(128.40)}",
        ],
    )
    _write_simple_pdf(
        rec_dir / "delta_flight_receipt.pdf",
        [
            "Merchant: Delta Air Lines",
            f"Date: {d(m2, 14)}",
            f"Roundtrip Client Onsite Airfare   {_rs(380.00)}",
            f"Taxes & Carrier Fees              {_rs(32.80)}",
            f"Total: {_rs(412.80)}",
        ],
    )
    # Discrepancy example: receipt shows Rs. 5,510, bank charged Rs. 6,080 (added tip)
    (rec_dir / "blue_bottle_lunch.txt").write_text(
        "\n".join(
            [
                "Merchant: Blue Bottle Client Lunch",
                f"Date: {d(m1, 18)}",
                f"Subtotal: {_rs(52.50)}",
                f"Tax: {_rs(5.50)}",
                f"Total: {_rs(58.00)}",
            ]
        ),
        encoding="utf-8",
    )
    (rec_dir / "aws_month3_receipt.txt").write_text(
        "\n".join(
            [
                "Merchant: Amazon Web Services",
                f"Date: {d(m3, 5)}",
                f"EC2 & RDS Production Usage   {_rs(268.00)}",
                f"Total: {_rs(268.00)}",
            ]
        ),
        encoding="utf-8",
    )

    # 4. Seed accounts, invoices (paid, sent, overdue), and budgets
    with get_conn(settings.db_path) as conn:
        ensure_account(conn, "Business Checking", profile="business", opening_balance=_inr(14500.0))
        ensure_account(conn, "Personal Checking", profile="personal", opening_balance=_inr(6200.0))
        ensure_account(conn, "Personal Card", profile="personal", account_type="credit_card", opening_balance=0.0)

        now_iso = utc_now_iso()
        invoices = [
            ("INV-1042", "Northstar Labs", "ap@northstarlabs.io", "Q3 Product Design Sprint", d(m2, 1), d(m2, 15), _inr(3600.0), "sent"),
            ("INV-1043", "Northbound Health", "finance@northboundhealth.com", "API Integration Milestone", d(m2, 10), d(m2, 24), _inr(2750.0), "sent"),
            ("INV-1044", "Brightleaf Retail", "billing@brightleaf.co", "Analytics Dashboard Retainer", d(m1, 20), d(m2, 5), _inr(2400.0), "sent"),
            ("INV-1045", "Kestrel Logistics", "accounts@kestrellogistics.com", "Automation Audit & Setup", d(m2, 18), (today - timedelta(days=9)).isoformat(), _inr(1850.0), "sent"),
            ("INV-1046", "Verve Media", "ap@vervemedia.tv", "Landing Page Optimization", today.isoformat(), (today + timedelta(days=14)).isoformat(), _inr(2200.0), "sent"),
        ]
        for inv in invoices:
            conn.execute(
                """
                INSERT INTO invoices (
                    invoice_number, client_name, client_email, description,
                    issue_date, due_date, amount, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*inv, now_iso),
            )

        budgets = [
            ("business", "Software & Cloud", 250.0),
            ("business", "Business Meals (50%)", 150.0),
            ("business", "Contractor Payments", 1000.0),
            ("personal", "Groceries", 350.0),
            ("personal", "Personal Dining", 120.0),
            ("personal", "Entertainment & Fitness", 60.0),
        ]
        for prof, cat, lim in budgets:
            conn.execute(
                "INSERT INTO budgets (profile, category, monthly_limit) VALUES (?, ?, ?)",
                (prof, cat, _inr(lim)),
            )

    return {
        "statements_dir": str(stmt_dir),
        "receipts_dir": str(rec_dir),
        "files_created": [
            str(biz_csv),
            str(pers_xlsx),
            str(rec_dir / "staples_receipt.pdf"),
            str(rec_dir / "delta_flight_receipt.pdf"),
            str(rec_dir / "blue_bottle_lunch.txt"),
            str(rec_dir / "aws_month3_receipt.txt"),
        ],
    }
