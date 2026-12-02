"""Guardrails between the model and everything else.

* The model can only call allow-listed tools; anything else is refused and audited.
* The model never writes SQL: fix DDL comes from deterministic templates, keyed by finding id.
* Free text the model writes (ticket notes, final summary) is scrubbed for card numbers,
  e-mail addresses and long account-like digit runs before it is stored or printed.
* No tool executes DDL. Executing an approved fix is a separate, human-only CLI path.
"""

from __future__ import annotations

import re

# Words that must never appear as a tool name the model can reach.
FORBIDDEN_TOOL_WORDS = ("execute", "apply", "approve", "drop", "delete", "run_sql", "shell")

_DIGITS = re.compile(r"(?<![\w.])(?:\d[ -]?){12,18}\d(?![\w.])")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_LONG_NUMBER = re.compile(r"(?<![\w.#-])\d{9,}(?![\w.])")


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def scrub(text: str) -> tuple[str, int]:
    """Redact card numbers (Luhn-valid 13-19 digits), e-mails and 9+ digit runs. Returns (text, n)."""
    n = 0

    def pan(m: re.Match[str]) -> str:
        nonlocal n
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            n += 1
            return "[REDACTED-PAN]"
        return m.group(0)

    def other(label: str):
        def sub(m: re.Match[str]) -> str:
            nonlocal n
            n += 1
            return f"[REDACTED-{label}]"

        return sub

    text = _DIGITS.sub(pan, text)
    text = _EMAIL.sub(other("EMAIL"), text)
    text = _LONG_NUMBER.sub(other("NUMBER"), text)
    return text, n


def check_tool_names(names: list[str]) -> None:
    for name in names:
        low = name.lower()
        bad = [w for w in FORBIDDEN_TOOL_WORDS if w in low]
        if bad:
            raise AssertionError(f"tool {name!r} looks like it can change data ({bad}); not allowed")
