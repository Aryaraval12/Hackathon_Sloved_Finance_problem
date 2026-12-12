"""Currency formatting helpers (default: Indian Rupees with lakh/crore grouping)."""

from __future__ import annotations

import os

DEFAULT_SYMBOL = "₹"


def currency_symbol() -> str:
    """Symbol shown in front of amounts. Override with FINPILOT_CURRENCY_SYMBOL."""
    return os.environ.get("FINPILOT_CURRENCY_SYMBOL", DEFAULT_SYMBOL)


def _indian_group(int_digits: str) -> str:
    """Group digits the Indian way: 1234567 -> 12,34,567."""
    if len(int_digits) <= 3:
        return int_digits
    head, tail = int_digits[:-3], int_digits[-3:]
    parts: list[str] = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def money(amount: float | int | None, decimals: int = 2) -> str:
    """Format a number as money, e.g. 2641886.5 -> '₹26,41,886.50'."""
    value = float(amount or 0.0)
    sign = "-" if value < 0 else ""
    text = f"{abs(value):.{decimals}f}"
    int_part, _, frac = text.partition(".")
    grouped = _indian_group(int_part)
    body = f"{grouped}.{frac}" if frac else grouped
    return f"{sign}{currency_symbol()}{body}"
