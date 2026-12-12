"""FastAPI application and REST API for FinPilot."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from finpilot.agent import FinPilotAgent
from finpilot.config import Settings
from finpilot.db import get_conn, init_db, rows_to_dicts, utc_now_iso
from finpilot.demo_data import seed_demo_workspace
from finpilot.engines.categorizer import categorize_transactions, learn_merchant_rule
from finpilot.engines.forecasting import build_cashflow_forecast, evaluate_budgets
from finpilot.engines.invoicing import generate_invoice_followups, refresh_invoice_statuses
from finpilot.engines.reconciler import run_reconciliation
from finpilot.engines.tax_prep import export_tax_packet, generate_tax_summary
from finpilot.parsers.receipt_parser import parse_receipt_file
from finpilot.parsers.statement_parser import parse_statement_file

STATIC_DIR = Path(__file__).parent / "static"


class AskRequest(BaseModel):
    question: str


class TxUpdateRequest(BaseModel):
    profile: str
    category: str
    tax_deductible: bool = False
    deductible_rate: float = 1.0
    learn_rule: bool = True


class InvoiceCreateRequest(BaseModel):
    invoice_number: str
    client_name: str
    client_email: str = ""
    description: str = ""
    issue_date: str
    due_date: str
    amount: float


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings.load()
    init_db(cfg.db_path)

    app = FastAPI(title="FinPilot Money Automation Agent", version="0.1.0")
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))

    @app.get("/api/overview")
    def api_overview(profile: str = "all") -> dict[str, Any]:
        if profile not in {"all", "business", "personal"}:
            raise HTTPException(status_code=400, detail="Invalid profile")
        with get_conn(cfg.db_path) as conn:
            inv_summary = refresh_invoice_statuses(conn)
            budgets = evaluate_budgets(conn, profile=profile)
            forecast = build_cashflow_forecast(conn, profile=profile, tax_rate=cfg.tax_rate)
            tax = generate_tax_summary(conn, cfg)
            anomalies = rows_to_dicts(
                conn.execute(
                    "SELECT id, tx_date, merchant, description, amount, profile, anomaly_flag FROM transactions WHERE anomaly_flag != '' ORDER BY tx_date DESC"
                ).fetchall()
            )
            recent_runs = rows_to_dicts(
                conn.execute(
                    "SELECT id, run_type, prompt, summary, actions_json, created_at FROM agent_runs ORDER BY id DESC LIMIT 10"
                ).fetchall()
            )
            tx_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            rec_count = conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]

        return {
            "profile": profile,
            "counts": {"transactions": tx_count, "receipts": rec_count, "anomalies": len(anomalies)},
            "forecast": forecast,
            "budgets": budgets,
            "invoices": inv_summary,
            "tax": tax,
            "anomalies": anomalies,
            "recent_runs": recent_runs,
        }

    @app.post("/api/demo/init")
    def api_init_demo() -> dict[str, Any]:
        seeded = seed_demo_workspace(cfg, reset=True)
        agent = FinPilotAgent(cfg)
        res = agent.run_autopilot(
            statements_dir=Path(seeded["statements_dir"]),
            receipts_dir=Path(seeded["receipts_dir"]),
        )
        return {"status": "ok", "briefing": res["briefing"], "actions": res["actions"]}

    @app.post("/api/autopilot")
    def api_autopilot() -> dict[str, Any]:
        agent = FinPilotAgent(cfg)
        return agent.run_autopilot()

    @app.post("/api/ask")
    def api_ask(payload: AskRequest) -> dict[str, Any]:
        if not payload.question.strip():
            raise HTTPException(status_code=400, detail="Question cannot be empty")
        agent = FinPilotAgent(cfg)
        return agent.ask(payload.question)

    @app.get("/api/transactions")
    def api_transactions(
        profile: str = "all", search: str = "", flagged_only: bool = False
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if profile in {"personal", "business"}:
            clauses.append("t.profile = ?")
            params.append(profile)
        if flagged_only:
            clauses.append("(t.anomaly_flag != '' OR t.needs_review = 1)")
        if search.strip():
            clauses.append("(LOWER(t.description) LIKE ? OR LOWER(t.merchant) LIKE ? OR LOWER(t.category) LIKE ?)")
            term = f"%{search.strip().lower()}%"
            params.extend([term, term, term])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with get_conn(cfg.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT t.*, a.name AS account_name
                FROM transactions t
                LEFT JOIN accounts a ON a.id = t.account_id
                {where}
                ORDER BY t.tx_date DESC, t.id DESC
                LIMIT 300
                """,
                params,
            ).fetchall()
        return rows_to_dicts(rows)

    @app.patch("/api/transactions/{tx_id}")
    def api_update_transaction(tx_id: int, payload: TxUpdateRequest) -> dict[str, Any]:
        if payload.profile not in {"personal", "business"}:
            raise HTTPException(status_code=400, detail="Profile must be personal or business")
        with get_conn(cfg.db_path) as conn:
            tx = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            if not tx:
                raise HTTPException(status_code=404, detail="Transaction not found")
            ded_int = 1 if payload.tax_deductible else 0
            ded_rate = payload.deductible_rate if payload.tax_deductible else 0.0
            conn.execute(
                """
                UPDATE transactions
                SET profile = ?, category = ?, tax_deductible = ?, deductible_rate = ?,
                    confidence = 1.0, needs_review = 0
                WHERE id = ?
                """,
                (payload.profile, payload.category, ded_int, ded_rate, tx_id),
            )
            if payload.learn_rule:
                pattern = (tx["merchant"] or tx["description"]).strip().lower()[:32]
                learn_merchant_rule(
                    conn,
                    pattern=pattern,
                    merchant_name=tx["merchant"] or tx["description"][:40],
                    profile=payload.profile,
                    category=payload.category,
                    tax_deductible=payload.tax_deductible,
                    deductible_rate=ded_rate,
                )
        return {"status": "updated", "tx_id": tx_id}

    @app.post("/api/upload/statement")
    async def api_upload_statement(
        file: UploadFile = File(...),
        account_name: str = Form("Primary Checking"),
        profile: str = Form("business"),
    ) -> dict[str, Any]:
        dest = cfg.uploads_dir / Path(file.filename or "statement.csv").name
        try:
            cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as out:
                shutil.copyfileobj(file.file, out)
            with get_conn(cfg.db_path) as conn:
                ingest_res = parse_statement_file(conn, dest, account_name, profile)
                cat_res = categorize_transactions(conn, cfg, only_uncategorized=True)
                rec_res = run_reconciliation(conn, cfg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Could not process '{dest.name}': {exc}",
            ) from exc
        return {"ingestion": ingest_res, "categorization": cat_res, "reconciliation": rec_res}

    @app.post("/api/upload/receipt")
    async def api_upload_receipt(file: UploadFile = File(...)) -> dict[str, Any]:
        dest = cfg.uploads_dir / Path(file.filename or "receipt.pdf").name
        try:
            cfg.uploads_dir.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as out:
                shutil.copyfileobj(file.file, out)
            with get_conn(cfg.db_path) as conn:
                parsed = parse_receipt_file(conn, dest, cfg)
                rec_res = run_reconciliation(conn, cfg)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Could not process receipt '{dest.name}': {exc}",
            ) from exc
        return {"receipt": parsed, "reconciliation": rec_res}

    @app.get("/api/receipts")
    def api_receipts() -> list[dict[str, Any]]:
        with get_conn(cfg.db_path) as conn:
            rows = conn.execute(
                """
                SELECT r.*, t.tx_date AS matched_tx_date, t.description AS matched_tx_desc, t.amount AS matched_tx_amount
                FROM receipts r
                LEFT JOIN transactions t ON t.id = r.matched_transaction_id
                ORDER BY r.id DESC
                """
            ).fetchall()
        return rows_to_dicts(rows)

    @app.get("/api/invoices")
    def api_invoices() -> dict[str, Any]:
        with get_conn(cfg.db_path) as conn:
            summary = refresh_invoice_statuses(conn)
            rows = rows_to_dicts(
                conn.execute("SELECT * FROM invoices ORDER BY due_date ASC").fetchall()
            )
        return {"summary": summary, "invoices": rows}

    @app.post("/api/invoices")
    def api_create_invoice(payload: InvoiceCreateRequest) -> dict[str, Any]:
        with get_conn(cfg.db_path) as conn:
            existing = conn.execute(
                "SELECT id FROM invoices WHERE invoice_number = ?", (payload.invoice_number,)
            ).fetchone()
            if existing:
                raise HTTPException(status_code=409, detail="Invoice number already exists")
            cur = conn.execute(
                """
                INSERT INTO invoices (
                    invoice_number, client_name, client_email, description,
                    issue_date, due_date, amount, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'sent', ?)
                """,
                (
                    payload.invoice_number,
                    payload.client_name,
                    payload.client_email,
                    payload.description,
                    payload.issue_date,
                    payload.due_date,
                    payload.amount,
                    utc_now_iso(),
                ),
            )
            refresh_invoice_statuses(conn)
            return {"status": "created", "id": int(cur.lastrowid)}

    @app.post("/api/invoices/{inv_id}/mark-paid")
    def api_mark_invoice_paid(inv_id: int) -> dict[str, Any]:
        with get_conn(cfg.db_path) as conn:
            inv = conn.execute("SELECT id FROM invoices WHERE id = ?", (inv_id,)).fetchone()
            if not inv:
                raise HTTPException(status_code=404, detail="Invoice not found")
            conn.execute(
                "UPDATE invoices SET status = 'paid', paid_date = ? WHERE id = ?",
                (date.today().isoformat(), inv_id),
            )
        return {"status": "paid", "id": inv_id}

    @app.post("/api/invoices/followups")
    def api_invoice_followups() -> list[dict[str, Any]]:
        with get_conn(cfg.db_path) as conn:
            return generate_invoice_followups(conn, record_reminder=True)

    @app.get("/api/tax/export")
    def api_tax_export() -> dict[str, str]:
        with get_conn(cfg.db_path) as conn:
            paths = export_tax_packet(conn, cfg)
        return {
            "markdown_file": Path(paths["markdown_path"]).name,
            "csv_file": Path(paths["csv_path"]).name,
            **paths,
        }

    @app.get("/api/tax/download/{filename}")
    def api_tax_download(filename: str) -> FileResponse:
        safe_name = Path(filename).name
        target = cfg.exports_dir / safe_name
        if not target.exists():
            raise HTTPException(status_code=404, detail="Export file not found")
        return FileResponse(path=target, filename=safe_name)

    return app


app = create_app()
