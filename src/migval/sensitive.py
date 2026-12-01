"""Sensitive-data classification by column name, and masking of values shown in reports.

Name-based classification is a first pass, not a data-discovery tool: tag anything it
misses with `sensitive_data.columns` in the config.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from .compare.naming import to_snake


@dataclass(frozen=True)
class Sensitivity:
    klass: str  # card_security_code | pin_data | card_number | account_number | national_id | ...
    category: str  # PCI-SAD | PCI | PII | FINANCIAL | SECRET
    note: str


# Order matters: the first match wins.
_RULES: list[tuple[re.Pattern[str], Sensitivity]] = [
    (
        re.compile(r"(^|_)(cvv2?|cvc2?|cav2|cid|card_verification\w*|card_security_code)($|_)"),
        Sensitivity(
            "card_security_code", "PCI-SAD", "PCI DSS forbids storing this after authorisation (Req. 3.3.1)"
        ),
    ),
    (
        re.compile(r"(^|_)(pin|pin_block|pvv|track_?[12]|track_data|magstripe)($|_)"),
        Sensitivity(
            "pin_or_track_data", "PCI-SAD", "PIN / track data must never be stored (PCI DSS Req. 3.3.1)"
        ),
    ),
    (
        re.compile(
            r"(card_?(no|num|number)|primary_account_number|^pan$|cc_?(no|num|number)|credit_card(_no)?$)"
        ),
        Sensitivity("card_number", "PCI", "PAN: render unreadable at rest (PCI DSS Req. 3.5)"),
    ),
    (
        re.compile(r"(acc(oun)?t_?(no|num|number)$|^iban$|_iban$|bank_account(_no)?$|^account_no)"),
        Sensitivity("account_number", "FINANCIAL", "Bank account identifier"),
    ),
    (
        re.compile(
            r"(^|_)(ssn|social_security\w*|aadhaar\w*|aadhar\w*|national_id\w*|nin|tax_id|tin|"
            r"pan_?(no|number|card)|passport\w*|nric|sin|voter_id|driving_licen[cs]e\w*)($|_)"
        ),
        Sensitivity("national_id", "PII", "Government identifier"),
    ),
    (
        re.compile(r"(^|_)(dob|date_of_birth|birth_date|birth_dt)($|_)"),
        Sensitivity("date_of_birth", "PII", "Personal data"),
    ),
    (
        re.compile(
            r"(^|_)(email\w*|e_mail|phone\w*|mobile\w*|msisdn|address\w*|addr_?\d?|post_?code|zip(_code)?|pin_?code)($|_)"
        ),
        Sensitivity("contact_details", "PII", "Personal data"),
    ),
    (
        re.compile(
            r"(^|_)(first_name|last_name|full_name|middle_name|maiden_name|customer_name|surname|given_name)($|_)"
        ),
        Sensitivity("personal_name", "PII", "Personal data"),
    ),
    (
        re.compile(r"(^|_)(password\w*|passwd|pwd(_hash)?|secret\w*|api_key|access_token|otp_secret)($|_)"),
        Sensitivity(
            "credential", "SECRET", "Credentials: should be hashed / vaulted, never migrated in clear"
        ),
    ),
]

CATEGORY_RANK = {"PCI-SAD": 5, "PCI": 4, "SECRET": 3, "FINANCIAL": 2, "PII": 1}

_MANUAL = {
    "card_security_code": "PCI-SAD",
    "pin_or_track_data": "PCI-SAD",
    "card_number": "PCI",
    "account_number": "FINANCIAL",
    "credential": "SECRET",
}


def classify(column_name: str) -> Sensitivity | None:
    key = to_snake(column_name)
    if re.search(r"(^|_)pin_?code($|_)", key):  # Indian postal PIN code, not a card PIN
        return next(s for p, s in _RULES if s.klass == "contact_details")
    for pattern, sens in _RULES:
        if pattern.search(key):
            return sens
    return None


def manual(klass: str) -> Sensitivity:
    return Sensitivity(klass, _MANUAL.get(klass, "PII"), "Tagged in config")


def mask(value: Any, keep: int = 4) -> str:
    """Show only the last `keep` characters plus a short hash, so equal values still look equal."""
    if value is None:
        return "NULL"
    s = value.hex() if isinstance(value, (bytes, bytearray, memoryview)) else str(value)
    digest = hashlib.sha256(s.encode("utf-8")).hexdigest()[:6]
    tail = s[-keep:] if len(s) > keep + 2 else ""
    return f"{'•' * min(max(len(s) - len(tail), 1), 8)}{tail} #{digest}"
