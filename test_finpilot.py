"""End-to-end tests for FinPilot parsers, engines, agent, CLI, and FastAPI app."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from finpilot.agent import FinPilotAgent
from finpilot.config import Settings
from finpilot.db import get_conn, init_db
from finpilot.demo_data import seed_demo_workspace
from finpilot.engines.categorizer import categorize_transactions, learn_merchant_rule
from finpilot.engines.invoicing import generate_invoice_followups
from finpilot.engines.reconciler import run_reconciliation
from finpilot.engines.tax_prep import export_tax_packet, generate_tax_summary
from finpilot.parsers.receipt_parser import parse_receipt_file
from finpilot.parsers.statement_parser import parse_statement_file
from finpilot.web.app import create_app


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=tmp_path,
        db_path=tmp_path / "test_finpilot.db",
        uploads_dir=tmp_path / "uploads",
        exports_dir=tmp_path / "exports",
        gemini_api_key="",
        gemini_model="gemini-2.5-flash",
        tax_rate=0.25,
        receipt_required_threshold=5000.0,
    )


def test_demo_autopilot_pipeline(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
    cfg.exports_dir.mkdir(parents=True, exist_ok=True)

    seeded = seed_demo_workspace(cfg, reset=True)
    agent = FinPilotAgent(cfg)
    result = agent.run_autopilot(
        statements_dir=Path(seeded["statements_dir"]),
        receipts_dir=Path(seeded["receipts_dir"]),
    )

    # 15 business CSV + 15 personal XLSX rows = 30 transactions
    assert result["categorization"]["processed"] == 30
    assert result["reconciliation"]["matched_receipts"] >= 3
    assert result["reconciliation"]["discrepancies"] == 1  # Blue Bottle Rs.5,510 receipt vs Rs.6,080 bank
    assert result["reconciliation"]["matched_invoices"] == 2  # INV-1042 & INV-1043 matched deposits
    assert result["reconciliation"]["duplicate_charges"] >= 1  # Figma double charge
    assert result["reconciliation"]["price_spikes"] >= 1  # AWS spike

    # Overdue invoices (INV-1044 & INV-1045) should have generated follow-up drafts
    followups = result["invoices"]["followups"]
    overdue_nums = {f["invoice_number"] for f in followups}
    assert {"INV-1044", "INV-1045"}.issubset(overdue_nums)

    # Tax summary & packet export
    tax = result["tax_summary"]
    assert tax["business_gross_income"] > 0
    assert tax["business_deductible_expenses"] > 0
    assert tax["estimated_annual_tax_reserve"] > 0

    with get_conn(cfg.db_path) as conn:
        exported = export_tax_packet(conn, cfg)
        assert Path(exported["markdown_path"]).exists()
        assert Path(exported["csv_path"]).exists()


def test_deduplication_and_learned_rules(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
    cfg.exports_dir.mkdir(parents=True, exist_ok=True)
    init_db(cfg.db_path)

    csv_path = tmp_path / "custom.csv"
    csv_path.write_text(
        "Date,Description,Amount,Account,Profile\n"
        "2026-11-10,ACME COFFEE ROASTERS,-18.50,Business Checking,business\n",
        encoding="utf-8",
    )

    with get_conn(cfg.db_path) as conn:
        first = parse_statement_file(conn, csv_path)
        second = parse_statement_file(conn, csv_path)
        assert first["inserted"] == 1
        assert second["inserted"] == 0
        assert second["skipped_duplicates"] == 1

        learn_merchant_rule(
            conn,
            pattern="acme coffee",
            merchant_name="Acme Coffee",
            profile="business",
            category="Business Meals (50%)",
            tax_deductible=True,
            deductible_rate=0.5,
        )
        categorize_transactions(conn, cfg, only_uncategorized=False)
        row = conn.execute("SELECT * FROM transactions").fetchone()
        assert row["merchant"] == "Acme Coffee"
        assert row["category"] == "Business Meals (50%)"
        assert row["deductible_rate"] == 0.5


def test_image_receipt_fallback_parsing(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
    cfg.exports_dir.mkdir(parents=True, exist_ok=True)
    init_db(cfg.db_path)

    img_path = tmp_path / "2026-11-15_apple_store_89.00.png"
    Image.new("RGB", (120, 120), color="white").save(img_path)

    with get_conn(cfg.db_path) as conn:
        res = parse_receipt_file(conn, img_path, cfg)
        assert res["status"] == "parsed"
        assert res["receipt_date"] == "2026-11-15"
        assert res["total_amount"] == 89.0
        assert "Apple Store" in res["merchant"]


def test_invoice_followup_tiers(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
    cfg.exports_dir.mkdir(parents=True, exist_ok=True)
    init_db(cfg.db_path)

    today = date(2026, 12, 12)
    with get_conn(cfg.db_path) as conn:
        conn.execute(
            "INSERT INTO invoices (invoice_number, client_name, issue_date, due_date, amount, status, created_at) VALUES (?, ?, ?, ?, ?, 'sent', '2026-11-01')",
            ("INV-1", "Gentle Co", "2026-11-20", (today - timedelta(days=4)).isoformat(), 500.0),
        )
        conn.execute(
            "INSERT INTO invoices (invoice_number, client_name, issue_date, due_date, amount, status, created_at) VALUES (?, ?, ?, ?, ?, 'sent', '2026-11-01')",
            ("INV-2", "Urgent Co", "2026-10-01", (today - timedelta(days=35)).isoformat(), 1500.0),
        )
        drafts = generate_invoice_followups(conn, as_of=today, record_reminder=True)
        tones = {d["invoice_number"]: d["tone"] for d in drafts}
        assert tones["INV-1"] == "gentle_reminder"
        assert tones["INV-2"] == "urgent_escalation"


def test_fastapi_endpoints(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
    cfg.exports_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(cfg)
    client = TestClient(app)

    assert client.get("/").status_code == 200
    assert client.post("/api/demo/init").status_code == 200

    ov = client.get("/api/overview?profile=business").json()
    assert ov["counts"]["transactions"] == 30
    assert ov["forecast"]["starting_cash"] > 0

    ask_res = client.post("/api/ask", json={"question": "What invoices are overdue?"}).json()
    assert "INV-1044" in ask_res["answer"]

    txs = client.get("/api/transactions?profile=personal").json()
    assert len(txs) == 15

    exp = client.get("/api/tax/export").json()
    assert client.get(f"/api/tax/download/{exp['csv_file']}").status_code == 200


def test_order_sales_csv_and_friendly_upload_errors(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
    cfg.exports_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(cfg)
    client = TestClient(app)

    sales_csv = (
        "Order_ID,Order_Date,Customer_Name,Product,Category,Quantity,Unit_Price,Total_Amount,Payment_Method,City\n"
        "1001,2026-01-05,Rahul Shah,Laptop,Electronics,1,55000,55000,Credit Card,Ahmedabad\n"
        "1002,2026-01-06,Priya Patel,Mobile Phone,Electronics,2,18000,36000,UPI,Surat\n"
        "1003,2026-01-08,Amit Kumar,Office Chair,Furniture,3,4500,13500,Cash,Vadodara\n"
    )
    resp = client.post(
        "/api/upload/statement",
        files={"file": ("orders.csv", sales_csv.encode("utf-8"), "text/csv")},
        data={"account_name": "Business Sales", "profile": "business"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ingestion"]["inserted"] == 3

    txs = client.get("/api/transactions?profile=business").json()
    assert len(txs) == 3
    assert txs[0]["tx_type"] == "income"
    assert txs[0]["category"] in {"Electronics", "Furniture"}

    # Invalid CSV missing required columns returns clean 400 with helpful detail, never 500
    bad_csv = "Foo,Bar\n1,2\n"
    bad_resp = client.post(
        "/api/upload/statement",
        files={"file": ("bad.csv", bad_csv.encode("utf-8"), "text/csv")},
        data={"account_name": "Business Checking", "profile": "business"},
    )
    assert bad_resp.status_code == 400
    assert "Date column" in bad_resp.json()["detail"]
