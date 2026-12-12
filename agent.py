"""Autonomous FinPilot agent orchestrator with tool calling and offline fallback."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from finpilot.config import Settings
from finpilot.currency import money
from finpilot.db import get_conn, init_db, log_agent_run
from finpilot.engines.categorizer import categorize_transactions
from finpilot.engines.forecasting import build_cashflow_forecast, evaluate_budgets
from finpilot.engines.invoicing import generate_invoice_followups, refresh_invoice_statuses
from finpilot.engines.reconciler import run_reconciliation
from finpilot.engines.tax_prep import generate_tax_summary
from finpilot.parsers.receipt_parser import IMAGE_EXTENSIONS, TEXT_EXTENSIONS, parse_receipt_file
from finpilot.parsers.statement_parser import parse_statement_file


class FinPilotAgent:
    """Coordinates financial ingestion, reconciliation, forecasting, invoicing, and Q&A."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        init_db(settings.db_path)

    def ingest_directory(
        self,
        conn: sqlite3.Connection,
        statements_dir: Path | None = None,
        receipts_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Ingest any statement or receipt files from local directories."""
        statement_results: list[dict[str, Any]] = []
        receipt_results: list[dict[str, Any]] = []

        if statements_dir and statements_dir.exists():
            for path in sorted(statements_dir.iterdir()):
                if path.is_file() and path.suffix.lower() in {".csv", ".xlsx", ".xlsm"}:
                    statement_results.append(parse_statement_file(conn, path))

        if receipts_dir and receipts_dir.exists():
            valid_ext = {".pdf"} | IMAGE_EXTENSIONS | TEXT_EXTENSIONS
            for path in sorted(receipts_dir.iterdir()):
                if path.is_file() and path.suffix.lower() in valid_ext:
                    receipt_results.append(parse_receipt_file(conn, path, self.settings))

        return {
            "statements": statement_results,
            "receipts": receipt_results,
        }

    def run_autopilot(
        self,
        statements_dir: Path | None = None,
        receipts_dir: Path | None = None,
        as_of: date | None = None,
    ) -> dict[str, Any]:
        """Run the full end-to-end money automation pipeline and build an action briefing."""
        with get_conn(self.settings.db_path) as conn:
            ingest_res = self.ingest_directory(conn, statements_dir, receipts_dir)
            cat_res = categorize_transactions(conn, self.settings, only_uncategorized=True)
            rec_res = run_reconciliation(conn, self.settings)
            inv_status = refresh_invoice_statuses(conn, as_of=as_of)
            followups = generate_invoice_followups(conn, as_of=as_of, record_reminder=True)
            budgets = evaluate_budgets(conn)
            forecast_all = build_cashflow_forecast(conn, profile="all", tax_rate=self.settings.tax_rate)
            forecast_biz = build_cashflow_forecast(conn, profile="business", tax_rate=self.settings.tax_rate)
            tax_summary = generate_tax_summary(conn, self.settings)

            actions: list[dict[str, Any]] = []
            if cat_res["needs_review"] > 0:
                actions.append(
                    {
                        "priority": "medium",
                        "area": "categorization",
                        "message": f"Review {cat_res['needs_review']} low-confidence transaction(s).",
                    }
                )
            if rec_res["discrepancies"] > 0:
                actions.append(
                    {
                        "priority": "high",
                        "area": "reconciliation",
                        "message": f"Resolve {rec_res['discrepancies']} receipt vs bank amount discrepancy(ies).",
                    }
                )
            if rec_res["duplicate_charges"] > 0:
                actions.append(
                    {
                        "priority": "high",
                        "area": "anomaly",
                        "message": f"Investigate {rec_res['duplicate_charges']} potential duplicate charge(s).",
                    }
                )
            if rec_res["price_spikes"] > 0:
                actions.append(
                    {
                        "priority": "medium",
                        "area": "anomaly",
                        "message": f"Check {rec_res['price_spikes']} vendor price spike(s).",
                    }
                )
            if tax_summary["missing_receipts_count"] > 0:
                actions.append(
                    {
                        "priority": "medium",
                        "area": "tax_prep",
                        "message": (
                            f"Attach {tax_summary['missing_receipts_count']} missing business receipt(s) "
                            f"(>= {money(self.settings.receipt_required_threshold, 0)}) for audit readiness."
                        ),
                    }
                )
            for fup in followups:
                actions.append(
                    {
                        "priority": "high",
                        "area": "invoicing",
                        "message": (
                            f"Send {fup['tone'].replace('_', ' ')} for {fup['invoice_number']} "
                            f"({fup['client_name']}, {money(fup['amount'])}, {fup['days_overdue']}d overdue)."
                        ),
                    }
                )
            for alert in budgets["alerts"]:
                actions.append(
                    {
                        "priority": "medium",
                        "area": "budget",
                        "message": f"Budget alert: {alert}",
                    }
                )

            briefing = self._format_briefing(
                cat_res=cat_res,
                rec_res=rec_res,
                inv_status=inv_status,
                followups=followups,
                budgets=budgets,
                forecast_all=forecast_all,
                tax_summary=tax_summary,
                actions=actions,
            )

            log_agent_run(
                conn,
                run_type="autopilot",
                summary=briefing,
                actions=actions,
            )

            return {
                "ingestion": ingest_res,
                "categorization": cat_res,
                "reconciliation": rec_res,
                "invoices": {"summary": inv_status, "followups": followups},
                "budgets": budgets,
                "forecast_all": forecast_all,
                "forecast_business": forecast_biz,
                "tax_summary": tax_summary,
                "actions": actions,
                "briefing": briefing,
            }

    def _format_briefing(self, **data: Any) -> str:
        cat = data["cat_res"]
        rec = data["rec_res"]
        inv = data["inv_status"]
        fc = data["forecast_all"]
        tax = data["tax_summary"]
        actions = data["actions"]
        p90 = fc["projections"][-1]["projected_ending_cash"] if fc["projections"] else fc["starting_cash"]

        lines = [
            f"Autopilot complete: categorized {cat['categorized']} tx(s), matched {rec['matched_receipts']} receipt(s) & {rec['matched_invoices']} invoice deposit(s).",
            f"Cash: {money(fc['starting_cash'])} current -> {money(p90)} projected in 90 days (avg net {money(fc['avg_monthly_net'])}/mo).",
            f"Receivables: {money(inv['total_outstanding'])} outstanding ({money(inv['total_overdue'])} overdue).",
            f"Tax Reserve ({tax['tax_year']}): {money(tax['estimated_annual_tax_reserve'])} est. annual ({money(tax['estimated_quarterly_payment'])}/quarter) on {money(tax['net_business_profit'])} net profit.",
            f"Action Queue: {len(actions)} item(s) need attention.",
        ]
        return "\n".join(lines)

    def _collect_snapshot(self, conn: sqlite3.Connection) -> dict[str, Any]:
        return {
            "budgets": evaluate_budgets(conn),
            "forecast_all": build_cashflow_forecast(conn, "all", self.settings.tax_rate),
            "forecast_business": build_cashflow_forecast(conn, "business", self.settings.tax_rate),
            "forecast_personal": build_cashflow_forecast(conn, "personal", self.settings.tax_rate),
            "invoices": refresh_invoice_statuses(conn),
            "overdue_invoices": [
                dict(r)
                for r in conn.execute(
                    "SELECT invoice_number, client_name, due_date, amount, status FROM invoices WHERE status != 'paid'"
                ).fetchall()
            ],
            "anomalies": [
                dict(r)
                for r in conn.execute(
                    "SELECT id, tx_date, merchant, description, amount, profile, anomaly_flag FROM transactions WHERE anomaly_flag != '' ORDER BY tx_date DESC LIMIT 20"
                ).fetchall()
            ],
            "tax": generate_tax_summary(conn, self.settings),
        }

    def ask(self, question: str) -> dict[str, Any]:
        """Answer a natural-language financial question or trigger an agent workflow."""
        q = question.strip()
        with get_conn(self.settings.db_path) as conn:
            lower = q.lower()
            if any(k in lower for k in ("run autopilot", "full check", "run everything")):
                res = self.run_autopilot()
                return {"answer": res["briefing"], "data": res, "mode": "autopilot"}

            snapshot = self._collect_snapshot(conn)

            if self.settings.gemini_api_key:
                try:
                    from google import genai

                    client = genai.Client(api_key=self.settings.gemini_api_key)
                    prompt = (
                        "You are FinPilot, an expert personal and small-business finance agent. "
                        "Answer the user's question accurately using ONLY the live ledger snapshot JSON below. "
                        "Cite exact numbers and actionable next steps concisely.\n\n"
                        f"Snapshot:\n{json.dumps(snapshot, indent=2)}\n\n"
                        f"User question: {q}"
                    )
                    resp = client.models.generate_content(
                        model=self.settings.gemini_model,
                        contents=prompt,
                    )
                    answer = resp.text.strip()
                    log_agent_run(conn, run_type="ask_llm", prompt=q, summary=answer)
                    return {"answer": answer, "data": snapshot, "mode": "gemini"}
                except Exception:
                    pass

            answer = self._deterministic_qa(lower, snapshot)
            log_agent_run(conn, run_type="ask_local", prompt=q, summary=answer)
            return {"answer": answer, "data": snapshot, "mode": "local"}

    def _deterministic_qa(self, lower: str, s: dict[str, Any]) -> str:
        if any(k in lower for k in ("tax", "deduct", "irs", "quarterly", "audit")):
            t = s["tax"]
            return (
                f"Tax Summary ({t['tax_year']}): Business gross income is {money(t['business_gross_income'])} "
                f"with {money(t['business_deductible_expenses'])} in deductible expenses, leaving "
                f"{money(t['net_business_profit'])} net profit. Estimated tax reserve ({t['effective_tax_rate']*100:.0f}%): "
                f"{money(t['estimated_annual_tax_reserve'])} ({money(t['estimated_quarterly_payment'])}/quarter). "
                f"Missing receipts >= {money(self.settings.receipt_required_threshold, 0)}: {t['missing_receipts_count']}."
            )
        if any(k in lower for k in ("invoice", "overdue", "client", "receivable", "unpaid")):
            inv = s["invoices"]
            open_list = ", ".join(
                f"{i['invoice_number']} ({i['client_name']}: {money(i['amount'])}, {i['status']})"
                for i in s["overdue_invoices"]
            )
            return (
                f"Receivables: {money(inv['total_outstanding'])} total outstanding, "
                f"{money(inv['total_overdue'])} overdue. Open invoices: {open_list or 'None'}."
            )
        if any(k in lower for k in ("anomal", "duplicate", "spike", "missing receipt", "reconcil", "discrepanc")):
            anoms = s["anomalies"]
            if not anoms:
                return "No active anomalies or discrepancies detected in your ledger."
            items = "; ".join(
                f"{a['tx_date']} {a['merchant'] or a['description']} ({money(a['amount'])}): {a['anomaly_flag']}"
                for a in anoms[:6]
            )
            return f"Detected {len(anoms)} flagged transaction(s): {items}"
        if any(k in lower for k in ("budget", "overspend", "spending")):
            b = s["budgets"]
            alerts = "; ".join(b["alerts"]) if b["alerts"] else "All categories are within budget."
            return (
                f"Budgets for {b['month']}: {money(b['total_spent'])} spent of {money(b['total_budget'])} budgeted. "
                f"Alerts: {alerts}"
            )
        if any(k in lower for k in ("cash", "forecast", "runway", "balance", "flow")):
            fc = s["forecast_all"]
            p90 = fc["projections"][-1]["projected_ending_cash"] if fc["projections"] else fc["starting_cash"]
            return (
                f"Cash-Flow Forecast: Current combined balance is {money(fc['starting_cash'])}. "
                f"Average monthly net is {money(fc['avg_monthly_net'])} "
                f"({money(fc['avg_monthly_income'])} in / {money(fc['avg_monthly_expenses'])} out). "
                f"90-day projected cash: {money(p90)}."
            )

        fc = s["forecast_all"]
        inv = s["invoices"]
        t = s["tax"]
        return (
            f"Overview: Combined cash {money(fc['starting_cash'])} | Avg monthly net {money(fc['avg_monthly_net'])} | "
            f"Overdue invoices {money(inv['total_overdue'])} | Est. tax reserve {money(t['estimated_annual_tax_reserve'])} | "
            f"Flagged anomalies: {len(s['anomalies'])}. Ask specifically about taxes, invoices, budgets, anomalies, or cash flow."
        )
