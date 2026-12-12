"""Command-line interface for FinPilot."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from finpilot.agent import FinPilotAgent
from finpilot.config import Settings
from finpilot.db import get_conn, init_db
from finpilot.demo_data import seed_demo_workspace
from finpilot.engines.forecasting import build_cashflow_forecast, evaluate_budgets
from finpilot.engines.invoicing import generate_invoice_followups
from finpilot.engines.reconciler import run_reconciliation
from finpilot.engines.tax_prep import export_tax_packet, generate_tax_summary
from finpilot.parsers.receipt_parser import parse_receipt_file
from finpilot.parsers.statement_parser import parse_statement_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="finpilot",
        description="FinPilot — Personal & Small-Business Money Automation Agent",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-demo", help="Generate realistic sample files and seed the database")

    p_auto = sub.add_parser("autopilot", help="Run full end-to-end money automation pipeline")
    p_auto.add_argument("--statements", type=Path, default=None, help="Directory with CSV/XLSX statements")
    p_auto.add_argument("--receipts", type=Path, default=None, help="Directory with PDF/image/text receipts")

    p_ing = sub.add_parser("ingest", help="Ingest a single bank statement or receipt file")
    p_ing.add_argument("kind", choices=["statement", "receipt"])
    p_ing.add_argument("file", type=Path)
    p_ing.add_argument("--account", default="Primary Checking")
    p_ing.add_argument("--profile", choices=["personal", "business"], default="business")

    sub.add_parser("reconcile", help="Reconcile receipts, invoices, and detect anomalies")
    sub.add_parser("invoices", help="Check invoice aging and generate overdue follow-up drafts")

    p_fc = sub.add_parser("forecast", help="Evaluate monthly budgets and 30/60/90-day cash flow")
    p_fc.add_argument("--profile", choices=["all", "business", "personal"], default="all")

    p_tax = sub.add_parser("tax", help="Generate tax summary and export packet")
    p_tax.add_argument("--export", action="store_true", help="Write Markdown + CSV tax packet to exports/")

    p_ask = sub.add_parser("ask", help="Ask the FinPilot agent a natural-language question")
    p_ask.add_argument("question", help="Question to ask")

    p_srv = sub.add_parser("serve", help="Start the local FastAPI web dashboard")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)
    settings = Settings.load()
    init_db(settings.db_path)
    agent = FinPilotAgent(settings)

    if args.command == "init-demo":
        seeded = seed_demo_workspace(settings, reset=True)
        res = agent.run_autopilot(
            statements_dir=Path(seeded["statements_dir"]),
            receipts_dir=Path(seeded["receipts_dir"]),
        )
        print(res["briefing"])
        return 0

    if args.command == "autopilot":
        stmt_dir = args.statements or (settings.base_dir / "sample_data" / "statements")
        rec_dir = args.receipts or (settings.base_dir / "sample_data" / "receipts")
        res = agent.run_autopilot(
            statements_dir=stmt_dir if stmt_dir.exists() else None,
            receipts_dir=rec_dir if rec_dir.exists() else None,
        )
        print(res["briefing"])
        return 0

    if args.command == "ingest":
        with get_conn(settings.db_path) as conn:
            if args.kind == "statement":
                res = parse_statement_file(conn, args.file, args.account, args.profile)
            else:
                res = parse_receipt_file(conn, args.file, settings)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "reconcile":
        with get_conn(settings.db_path) as conn:
            print(json.dumps(run_reconciliation(conn, settings), indent=2))
        return 0

    if args.command == "invoices":
        with get_conn(settings.db_path) as conn:
            print(json.dumps(generate_invoice_followups(conn), indent=2))
        return 0

    if args.command == "forecast":
        with get_conn(settings.db_path) as conn:
            out = {
                "budgets": evaluate_budgets(conn, profile=args.profile),
                "forecast": build_cashflow_forecast(conn, profile=args.profile, tax_rate=settings.tax_rate),
            }
        print(json.dumps(out, indent=2))
        return 0

    if args.command == "tax":
        with get_conn(settings.db_path) as conn:
            summary = generate_tax_summary(conn, settings)
            print(json.dumps(summary, indent=2))
            if args.export:
                paths = export_tax_packet(conn, settings)
                print(json.dumps(paths, indent=2))
        return 0

    if args.command == "ask":
        res = agent.ask(args.question)
        print(res["answer"])
        return 0

    if args.command == "serve":
        uvicorn.run("finpilot.web.app:app", host=args.host, port=args.port, reload=False)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
