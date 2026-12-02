"""Deterministic business-risk triage of findings.

The model never decides priority on its own: it reads this ranking and explains it.
Order: regulatory exposure first (data residency, card data, encryption), then money and
data loss, then integrity rules, then audit / operations, then everything else.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

from ..findings import Finding, Result, Severity
from ..sensitive import classify, mask

# tier: (label, what it means for the business)
TIERS: dict[int, tuple[str, str]] = {
    1: ("P1 regulatory", "Regulatory exposure: data residency, PCI DSS card data or encryption at rest"),
    2: ("P2 money / data loss", "Balances, amounts or records are lost, rounded or do not reconcile"),
    3: ("P3 integrity", "A business rule the source enforced is no longer enforced on the target"),
    4: ("P4 audit / operations", "Audit trail, batch jobs or performance differ"),
    5: ("P5 hygiene", "Low-risk difference to record or accept"),
}

RULE_TIER: dict[str, int] = {
    # tier 1: regulatory
    "MV-RESIDENCY": 1,
    "MV-PCI-SAD-STORED": 1,
    "MV-ENCRYPTION-LOST": 1,
    "MV-PCI-PAN-CLEAR": 1,
    "MV-RESIDENCY-UNKNOWN": 1,
    # tier 2: money and data loss
    "MV-RECON-MISMATCH": 2,
    "MV-RECON-GROUP-MISSING": 2,
    "MV-RECON-ERROR": 2,
    "MV-ROWCOUNT": 2,
    "MV-PROFILE-SUM": 2,
    "MV-PROFILE-NULLS": 2,
    "MV-PROFILE-MIN": 2,
    "MV-PROFILE-MAX": 2,
    "MV-PROFILE-MIN_LEN": 2,
    "MV-PROFILE-MAX_LEN": 2,
    "MV-SAMPLE-MISSING": 2,
    "MV-SAMPLE-DIFF": 2,
    "MV-TYPE-SCALE": 2,
    "MV-TYPE-NARROW": 2,
    "MV-TYPE-LENGTH": 2,
    "MV-TYPE-PRECISION": 2,
    "MV-TYPE-MISMATCH": 2,
    "MV-TYPE-TZ": 2,
    "MV-TYPE-TIME-DROPPED": 2,
    "MV-TBL-MISSING": 2,
    "MV-COL-MISSING": 2,
    # tier 3: integrity
    "MV-PK-MISSING": 3,
    "MV-PK-DIFF": 3,
    "MV-FK-MISSING": 3,
    "MV-UQ-MISSING": 3,
    "MV-NULL-RELAXED": 3,
    "MV-NULL-TIGHTENED": 3,
    "MV-CHECK-MISSING": 3,
    "MV-IDENTITY-LOST": 3,
    "MV-FK-RULE": 3,
    "MV-COLLATION-CI": 3,
    "MV-COL-EXTRA-NOTNULL": 3,
    "MV-TYPE-UNBOUNDED": 3,
    "MV-TYPE-RANGE": 3,
    "MV-TYPE-UNICODE": 3,
    "MV-TYPE-LOSSY": 3,
    # tier 4: audit / operations
    "MV-CODE-MISSING": 4,
    "MV-DEFAULT-MISSING": 4,
    "MV-TYPE-FRACTIONAL": 4,
    "MV-IDX-MISSING": 4,
    "MV-DATA-ERROR": 4,
}

# Inside a tier, these come first (the order of the list).
_RULE_ORDER = list(RULE_TIER)

# Categories whose source/target values are data, not metadata: always masked for the model.
VALUE_CATEGORIES = {"row_sample", "column_profile", "reconciliation"}


def finding_id(f: Finding) -> str:
    """Stable id: the same finding gets the same id on every run (needed for approvals)."""
    msg = re.sub(r"\d+", "#", f.message.split(" [banking policy")[0])  # counts may change between runs
    key = f"{f.rule}|{f.object}|{msg}".encode()
    return "F-" + hashlib.sha256(key).hexdigest()[:8]


def tier_of(f: Finding) -> int:
    t = RULE_TIER.get(f.rule or "", 5)
    if f.rule == "MV-CODE-MISSING" and "trigger" in f.message.lower():
        t = 4  # audit triggers stay in tier 4 but sort first there (see _sort_key)
    if f.severity == Severity.INFO:
        return 5
    return t


def _sort_key(f: Finding) -> tuple[Any, ...]:
    rule_pos = _RULE_ORDER.index(f.rule) if f.rule in _RULE_ORDER else len(_RULE_ORDER)
    trigger_first = 0 if "trigger" in f.message.lower() else 1
    return (tier_of(f), -f.severity.rank, rule_pos, trigger_first, f.object.lower())


@dataclass
class Triaged:
    id: str
    tier: int
    priority: str
    impact: str
    finding: Finding

    def to_dict(self, mask_values: bool = True) -> dict[str, Any]:
        f = self.finding
        return {
            "id": self.id,
            "priority": self.priority,
            "tier": self.tier,
            "severity": f.severity.value,
            "rule": f.rule,
            "category": f.category.value,
            "object": f.object,
            "message": f.message,
            "source": redact(f, f.source) if mask_values else f.source,
            "target": redact(f, f.target) if mask_values else f.target,
            "recommendation": f.recommendation,
            "business_impact": self.impact,
        }


def triage(result: Result, include_info: bool = False) -> list[Triaged]:
    rows = [f for f in result.findings if include_info or f.severity != Severity.INFO]
    out = []
    for f in sorted(rows, key=_sort_key):
        t = tier_of(f)
        label, impact = TIERS[t]
        out.append(Triaged(finding_id(f), t, label, impact, f))
    return out


def _column_of(obj: str) -> str:
    return obj.rsplit(".", 1)[-1]


def redact(f: Finding, value: Any) -> Any:
    """What the model may see of a finding's source/target value.

    Value-level findings (sampled rows, column profiles, control totals) on sensitive
    columns are masked; values in sensitive-data findings are reduced to type names.
    Schema metadata (type names, constraint names) passes through.
    """
    if value is None:
        return None
    sensitive = classify(_column_of(f.object)) is not None
    if f.category.value in VALUE_CATEGORIES and sensitive:
        if isinstance(value, dict):
            return {k: mask(v) for k, v in value.items()}
        if isinstance(value, list):
            return [mask(v) for v in value]
        return mask(value)
    if f.category.value == "row_sample":
        # Sample rows can carry personal data in columns the name classifier misses.
        return "[row values withheld from the agent; see the masked HTML report]"
    return value
