"""Controls that regulated financial institutions ask for on top of a schema diff:

* data residency: is the target in an approved region?
* sensitive data: card data that must not exist, encryption lost in transit, PAN in clear text
* banking policy: stricter severities for money, audit and integrity rules
"""

from __future__ import annotations

import fnmatch
import re
from typing import Any

from .compare.naming import NameMatcher, to_snake
from .config import Config, Connection
from .findings import Category, Finding, Result, Severity
from .models import Snapshot
from .sensitive import CATEGORY_RANK, Sensitivity, classify, manual
from .types import normalize

E, W, I = Severity.ERROR, Severity.WARNING, Severity.INFO

# --------------------------------------------------------------------------- residency
_AWS_HOST = re.compile(
    r"\.([a-z]{2}(?:-gov)?-[a-z]+-\d)\.(?:rds|redshift|redshift-serverless|docdb)\.amazonaws\.com(?:\.cn)?$"
)


def detect_region(conn: Connection) -> str | None:
    """Region from config, else from well-known endpoint host names (AWS embeds the region)."""
    if conn.region:
        return conn.region
    if conn.engine == "bigquery" and conn.location:
        return conn.location
    m = _AWS_HOST.search((conn.host or "").lower())
    return m.group(1) if m else None


def check_residency(tgt: Snapshot, allowed: list[str], result: Result) -> None:
    if not allowed:
        return
    ok = {a.lower() for a in allowed}
    where = f"{tgt.platform}/{tgt.service or tgt.engine}"
    result.metadata["residency"] = {"region": tgt.region, "allowed": allowed, "ok": None}
    if not tgt.region:
        result.add(
            Finding(
                W,
                Category.COMPLIANCE,
                "target",
                f"Target region unknown ({where}): residency not verified",
                None,
                None,
                "Set `target.region` (Azure/GCP endpoints do not reveal it).",
                "MV-RESIDENCY-UNKNOWN",
            )
        )
    elif tgt.region.lower() not in ok:
        result.metadata["residency"]["ok"] = False
        result.add(
            Finding(
                E,
                Category.COMPLIANCE,
                "target",
                f"Target region {tgt.region} is outside the approved regions",
                ", ".join(allowed),
                tgt.region,
                "Move the target or obtain a documented exception (e.g. data-localisation rules).",
                "MV-RESIDENCY",
            )
        )
    else:
        result.metadata["residency"]["ok"] = True
        result.add(
            Finding(
                I,
                Category.COMPLIANCE,
                "target",
                f"Target region {tgt.region} is approved",
                None,
                tgt.region,
                rule="MV-RESIDENCY-OK",
            )
        )


# --------------------------------------------------------------------------- sensitive data
def sensitive_columns(cfg: Config, src: Snapshot, names: NameMatcher | None = None) -> dict[str, Sensitivity]:
    """{lower-case schema.table.column (source side): Sensitivity}"""
    out: dict[str, Sensitivity] = {}
    sd = cfg.sensitive_data
    manual_map = {k.lower(): v for k, v in sd.columns.items()}
    for t in src.tables:
        for c in t.columns:
            fqn = f"{t.fqn}.{c.name}".lower()
            if any(fnmatch.fnmatch(fqn, p.lower()) for p in sd.ignore):
                continue
            s = manual(manual_map[fqn]) if fqn in manual_map else (classify(c.name) if sd.detect else None)
            if s:
                out[fqn] = s
    return out


def check_sensitive(
    cfg: Config, src: Snapshot, tgt: Snapshot, names: NameMatcher, result: Result
) -> dict[str, Sensitivity]:
    found = sensitive_columns(cfg, src)
    matched, _, extra_tables = names.pair_tables(src, tgt)
    inventory: list[dict[str, Any]] = []
    for s, t in matched:
        pairs, missing, extra_cols = names.pair_columns(s, t)
        for sc, tc in pairs:
            sens = found.get(f"{s.fqn}.{sc.name}".lower())
            if not sens:
                continue
            obj = f"{s.fqn}.{sc.name}"
            inventory.append(
                _inv(obj, sens, sc.data_type, f"{t.fqn}.{tc.name}", tc.data_type, sc.encrypted, tc.encrypted)
            )
            _rules_for(sens, obj, sc, tc, src, tgt, result)
        for sc in missing:
            sens = found.get(f"{s.fqn}.{sc.name}".lower())
            if sens:
                inventory.append(
                    _inv(f"{s.fqn}.{sc.name}", sens, sc.data_type, None, None, sc.encrypted, False)
                )
                if sens.category == "PCI-SAD":
                    _sad(f"{s.fqn}.{sc.name}", sens, result, in_target=False)
        for tc in extra_cols:  # a target-only CVV column is just as bad
            sens = classify(tc.name)
            if sens and sens.category == "PCI-SAD":
                _sad(f"{t.fqn}.{tc.name}", sens, result, in_target=True)
    for s in src.tables:  # sensitive columns of tables that were not migrated still belong in the inventory
        if not any(s is a for a, _ in matched):
            for sc in s.columns:
                sens = found.get(f"{s.fqn}.{sc.name}".lower())
                if sens:
                    inventory.append(
                        _inv(f"{s.fqn}.{sc.name}", sens, sc.data_type, None, None, sc.encrypted, False)
                    )
                    if sens.category == "PCI-SAD":
                        _sad(f"{s.fqn}.{sc.name}", sens, result, in_target=False)
    for t in extra_tables:
        for tc in t.columns:
            sens = classify(tc.name)
            if sens and sens.category == "PCI-SAD":
                _sad(f"{t.fqn}.{tc.name}", sens, result, in_target=True)

    inventory.sort(key=lambda r: (-CATEGORY_RANK.get(r["category"], 0), r["object"]))
    result.metadata["sensitive"] = inventory
    if inventory:
        cats: dict[str, int] = {}
        for r in inventory:
            cats[r["category"]] = cats.get(r["category"], 0) + 1
        summary = ", ".join(
            f"{n} {c}" for c, n in sorted(cats.items(), key=lambda x: -CATEGORY_RANK.get(x[0], 0))
        )
        result.add(
            Finding(
                I,
                Category.SENSITIVE_DATA,
                "*",
                f"{len(inventory)} sensitive column(s) in scope: {summary}",
                rule="MV-PII-INVENTORY",
            )
        )
    return found


def _inv(
    obj: str, s: Sensitivity, st: str, tobj: str | None, tt: str | None, se: bool, te: bool
) -> dict[str, Any]:
    return {
        "object": obj,
        "class": s.klass,
        "category": s.category,
        "note": s.note,
        "source_type": st,
        "target": tobj,
        "target_type": tt,
        "source_encrypted": se,
        "target_encrypted": te,
    }


def _sad(obj: str, s: Sensitivity, result: Result, in_target: bool) -> None:
    where = "target" if in_target else "source"
    result.add(
        Finding(
            E,
            Category.SENSITIVE_DATA,
            obj,
            f"Sensitive authentication data ({s.klass}) stored in the {where}",
            where,
            None,
            "Purge the column and its data; do not migrate it. " + s.note,
            "MV-PCI-SAD-STORED",
        )
    )


def _rules_for(sens: Sensitivity, obj: str, sc, tc, src: Snapshot, tgt: Snapshot, result: Result) -> None:
    if sens.category == "PCI-SAD":
        _sad(obj, sens, result, in_target=True)
        return
    if sc.encrypted and not tc.encrypted:
        result.add(
            Finding(
                E,
                Category.SENSITIVE_DATA,
                obj,
                "Column is encrypted at source but stored in clear text on the target",
                "encrypted",
                tc.data_type,
                "Re-apply column encryption / tokenisation on the target "
                "(e.g. pgcrypto + KMS, Always Encrypted, application-level envelope encryption).",
                "MV-ENCRYPTION-LOST",
            )
        )
    elif sens.klass == "card_number" and not tc.encrypted:
        canon = normalize(tgt.engine, tc)
        if canon.family == "string":
            result.add(
                Finding(
                    W,
                    Category.SENSITIVE_DATA,
                    obj,
                    "Card number column is plain text on the target: confirm values are tokenised or "
                    "truncated",
                    sc.data_type,
                    tc.data_type,
                    "PCI DSS Req. 3.5: store only tokens, truncated or encrypted PANs.",
                    "MV-PCI-PAN-CLEAR",
                )
            )


# --------------------------------------------------------------------------- banking policy
_MONEY_WORDS = {
    "amount",
    "amt",
    "balance",
    "bal",
    "price",
    "fee",
    "fees",
    "charge",
    "charges",
    "interest",
    "principal",
    "debit",
    "credit",
    "cost",
    "tax",
    "premium",
    "payment",
    "overdraft",
    "exposure",
    "limit",
    "total",
    "outstanding",
    "arrears",
    "emi",
    "installment",
    "instalment",
    "value",
    "notional",
    "settlement",
    "accrued",
    "accrual",
    "commission",
    "penalty",
    "rate",
}
_MONEY_TYPES = {"money", "smallmoney"}

ESCALATE_TO_ERROR = {
    "MV-NULL-RELAXED": "NOT NULL protects mandatory banking fields",
    "MV-CHECK-MISSING": "CHECK constraints encode business and regulatory rules",
    "MV-IDENTITY-LOST": "transaction / account identifiers must keep generating uniquely",
    "MV-TYPE-TZ": "booking and value timestamps must keep their offset",
    "MV-FK-RULE": "cascade rules change what happens to dependent financial records",
    "MV-COL-EXTRA-NOTNULL": "loads would fail for mandatory target columns",
    "MV-DATA-ERROR": "a data check that cannot run is not evidence",
    "MV-COLLATION-CI": "case-sensitivity changes uniqueness of customer and account identifiers",
}
_MONEY_RULES = {"MV-TYPE-PRECISION", "MV-TYPE-UNBOUNDED", "MV-TYPE-RANGE", "MV-TYPE-LOSSY"}


def is_monetary(column: str, raw_type: str | None) -> bool:
    if raw_type and raw_type.split("(")[0].strip().lower() in _MONEY_TYPES:
        return True
    return bool(set(to_snake(column).split("_")) & _MONEY_WORDS)


def apply_banking_policy(result: Result) -> int:
    """Raise severities that a bank's change board would treat as blockers. Returns findings changed."""
    changed = 0
    for f in result.findings:
        note = None
        if f.severity != E and f.rule in ESCALATE_TO_ERROR:
            note = ESCALATE_TO_ERROR[f.rule]
        elif f.severity != E and f.rule in _MONEY_RULES:
            col = f.object.rsplit(".", 1)[-1]
            if is_monetary(col, f.source if isinstance(f.source, str) else None):
                note = "monetary column: no approximation or unverified range is acceptable"
        elif f.severity != E and f.rule == "MV-CODE-MISSING" and "trigger" in f.message.lower():
            note = "triggers often enforce audit trails and posting rules"
        if note:
            f.severity = E
            f.message = f"{f.message} [banking policy: {note}]"
            changed += 1
    result.metadata["policy_escalations"] = changed
    return changed
