"""Control-total reconciliation: COUNT(*) and exact SUMs per group (currency, branch, product, GL code ...),
computed inside each database and compared to the last decimal place."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from ..config import Reconciliation
from ..connectors.base import Connector
from ..findings import Category, Finding, Severity
from ..models import Snapshot, Table
from .naming import NameMatcher
from .values import norm

E, W, I = Severity.ERROR, Severity.WARNING, Severity.INFO
MAX_GROUP_FINDINGS = 20


def _dec(v: Any) -> Decimal:
    if v is None:
        return Decimal(0)
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return Decimal(0)


def _find(snap: Snapshot, schema: str, name: str, names: NameMatcher) -> Table | None:
    key = names.table_key(schema, name)
    return next((t for t in snap.tables if names.table_key(t.schema, t.name) == key), None)


def _gkey(values: tuple[Any, ...]) -> tuple[str, ...]:
    out = []
    for v in values:
        n = norm(v)
        out.append("NULL" if n is None else str(n))
    return tuple(out)


def _query(conn: Connector, t: Table, groups: list[str], sums: list[str], where: str | None) -> dict:
    sel = [conn.ident(g) for g in groups]
    sel += ["COUNT(*) AS rc__n"]
    sel += [f"{conn.sum_expr(conn.ident(m))} AS rc__s{i}" for i, m in enumerate(sums)]
    sql = f"SELECT {', '.join(sel)} FROM {conn.table_ref(t.schema, t.name)}"
    if where:
        sql += f" WHERE {where}"
    if groups:
        sql += " GROUP BY " + ", ".join(conn.ident(g) for g in groups)
    out = {}
    for r in conn.query(sql):
        vals = list(r.values())
        key = _gkey(tuple(vals[: len(groups)]))
        out[key] = (int(vals[len(groups)] or 0), [_dec(v) for v in vals[len(groups) + 1 :]])
    return out


def run_reconciliations(
    rules: list[Reconciliation],
    src: Snapshot,
    tgt: Snapshot,
    names: NameMatcher,
    sc: Connector,
    tc: Connector,
) -> tuple[list[Finding], list[dict[str, Any]]]:
    findings: list[Finding] = []
    summaries: list[dict[str, Any]] = []
    for rule in rules:
        schema, _, table = rule.table.partition(".")
        s = _find(src, schema, table, names)
        if s is None:
            findings.append(
                Finding(
                    W,
                    Category.RECONCILIATION,
                    rule.table,
                    f"Reconciliation '{rule.name}': source table not found in scope",
                    rule="MV-RECON-ERROR",
                )
            )
            continue
        tkey = names.target_key_for(s)
        t = next((x for x in tgt.tables if names.table_key(x.schema, x.name) == tkey), None)
        if t is None:
            findings.append(
                Finding(
                    E,
                    Category.RECONCILIATION,
                    s.fqn,
                    f"Reconciliation '{rule.name}': target table missing",
                    rule="MV-RECON-ERROR",
                )
            )
            continue
        pairs = {a.name.lower(): b.name for a, b in names.pair_columns(s, t)[0]}
        src_cols = {c.name.lower(): c.name for c in s.columns}
        try:
            sg = [src_cols[g.lower()] for g in rule.group_by]
            sm = [src_cols[m.lower()] for m in rule.sum]
            tg = [pairs[g.lower()] for g in rule.group_by]
            tm = [pairs[m.lower()] for m in rule.sum]
        except KeyError as e:
            findings.append(
                Finding(
                    W,
                    Category.RECONCILIATION,
                    s.fqn,
                    f"Reconciliation '{rule.name}': column {e} not found on both sides",
                    rule="MV-RECON-ERROR",
                )
            )
            continue
        tol = Decimal(rule.tolerance)
        try:
            a = _query(sc, s, sg, sm, rule.source_where or rule.where)
            b = _query(tc, t, tg, tm, rule.target_where or rule.where)
        except Exception as e:  # keep going with the other rules
            findings.append(
                Finding(
                    E,
                    Category.RECONCILIATION,
                    s.fqn,
                    f"Reconciliation '{rule.name}' failed: {e}",
                    rule="MV-RECON-ERROR",
                )
            )
            continue

        bad: list[Finding] = []
        matched = 0
        for key in sorted(set(a) | set(b)):
            label = ", ".join(f"{g}={v}" for g, v in zip(rule.group_by, key, strict=False)) or "all rows"
            if key not in b:
                bad.append(
                    Finding(
                        E,
                        Category.RECONCILIATION,
                        s.fqn,
                        f"{rule.name}: group [{label}] missing in target",
                        _fmt(a[key], rule.sum),
                        None,
                        "Find the rows of this group that did not load.",
                        "MV-RECON-GROUP-MISSING",
                    )
                )
                continue
            if key not in a:
                bad.append(
                    Finding(
                        E,
                        Category.RECONCILIATION,
                        s.fqn,
                        f"{rule.name}: group [{label}] exists only in target",
                        None,
                        _fmt(b[key], rule.sum),
                        "Look for duplicated or mis-mapped rows.",
                        "MV-RECON-GROUP-MISSING",
                    )
                )
                continue
            (na, sa), (nb, sb) = a[key], b[key]
            diffs = []
            if na != nb:
                diffs.append(f"count {nb - na:+,}")
            for m, x, y in zip(rule.sum, sa, sb, strict=False):
                if abs(x - y) > tol:
                    diffs.append(f"{m} {y - x:+,}")
            if diffs:
                bad.append(
                    Finding(
                        E,
                        Category.RECONCILIATION,
                        s.fqn,
                        f"{rule.name}: [{label}] differs by {'; '.join(diffs)}",
                        _fmt(a[key], rule.sum),
                        _fmt(b[key], rule.sum),
                        "Trace the group's rows (rounding, truncated loads, duplicate postings).",
                        "MV-RECON-MISMATCH",
                    )
                )
            else:
                matched += 1
        findings += bad[:MAX_GROUP_FINDINGS]
        if len(bad) > MAX_GROUP_FINDINGS:
            findings.append(
                Finding(
                    E,
                    Category.RECONCILIATION,
                    s.fqn,
                    f"{rule.name}: {len(bad) - MAX_GROUP_FINDINGS} more groups differ (see JSON)",
                    rule="MV-RECON-MISMATCH",
                )
            )
        tot_a = [sum((v[1][i] for v in a.values()), Decimal(0)) for i in range(len(sm))]
        tot_b = [sum((v[1][i] for v in b.values()), Decimal(0)) for i in range(len(sm))]
        summaries.append(
            {
                "name": rule.name,
                "source": s.fqn,
                "target": t.fqn,
                "group_by": rule.group_by,
                "groups_source": len(a),
                "groups_target": len(b),
                "groups_matched": matched,
                "groups_failed": len(bad),
                "passed": not bad,
                "count_source": sum(v[0] for v in a.values()),
                "count_target": sum(v[0] for v in b.values()),
                "totals": [
                    {
                        "measure": m,
                        "source": f"{x:,}",
                        "target": f"{y:,}",
                        "difference": f"{y - x:+,}",
                        "equal": x == y,
                    }
                    for m, x, y in zip(rule.sum, tot_a, tot_b, strict=False)
                ],
            }
        )
        if not bad:
            findings.append(
                Finding(
                    I,
                    Category.RECONCILIATION,
                    s.fqn,
                    f"{rule.name}: all {matched} group(s) reconcile exactly",
                    rule="MV-RECON-PASS",
                )
            )
    return findings, summaries


def _fmt(entry: tuple[int, list[Decimal]], sums: list[str]) -> str:
    n, vals = entry
    return ", ".join([f"count={n:,}"] + [f"{m}={v:,}" for m, v in zip(sums, vals, strict=False)])
