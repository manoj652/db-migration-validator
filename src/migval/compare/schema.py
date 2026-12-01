"""Schema comparison: tables, columns, types, nullability, defaults, identity, keys,
indexes, check constraints, collation and code objects."""

from __future__ import annotations

import re
from collections import Counter

from ..config import Checks, Mapping
from ..findings import Category, Finding, Result, Severity, TableStat
from ..models import Column, Snapshot, Table
from ..types import compare_types, normalize
from .naming import NameMatcher

E, W, I = Severity.ERROR, Severity.WARNING, Severity.INFO

# Code objects that commonly have no 1:1 equivalent on the target engine.
_NO_EQUIVALENT = {
    (
        "oracle",
        "package",
    ): "Oracle packages have no direct equivalent; their routines usually become functions in a schema.",
    ("oracle", "synonym"): "Synonyms are usually replaced by search_path / views on the target.",
    ("sqlserver", "synonym"): "Synonyms are usually replaced by search_path / views on the target.",
    ("oracle", "type"): "Object types usually become composite types or tables on the target.",
}


class SchemaComparator:
    def __init__(self, src: Snapshot, tgt: Snapshot, mapping: Mapping, checks: Checks):
        self.src, self.tgt, self.checks = src, tgt, checks
        self.names = NameMatcher(mapping)
        self.warehouse = tgt.engine in ("redshift", "bigquery") or tgt.service == "synapse-dedicated-pool"
        self.out: list[Finding] = []
        self.stats: list[TableStat] = []

    def f(
        self, sev: Severity, cat: Category, obj: str, msg: str, src=None, tgt=None, rec=None, rule=None
    ) -> None:
        self.out.append(Finding(sev, cat, obj, msg, src, tgt, rec, rule))

    # ------------------------------------------------------------------ entry point
    def run(self) -> tuple[list[Finding], list[TableStat]]:
        auto = self.names.maybe_auto_map_schema(self.src, self.tgt)
        if auto:
            self.f(
                I,
                Category.TABLE,
                "*",
                f"Schemas auto-mapped {auto} (one schema on each side)",
                rule="MV-SCHEMA-AUTOMAP",
            )
        matched, missing, extra = self.names.pair_tables(self.src, self.tgt)
        for s in missing:
            self.f(
                E,
                Category.TABLE,
                s.fqn,
                "Table missing in target",
                s.fqn,
                None,
                "Create the table on the target or exclude it in `scope.exclude_tables`.",
                "MV-TBL-MISSING",
            )
            self.stats.append(
                TableStat(s.fqn, None, "missing_in_target", len(s.columns), 0, s.row_count_estimate)
            )
        for t in extra:
            self.f(I, Category.TABLE, t.fqn, "Table exists only in target", None, t.fqn, rule="MV-TBL-EXTRA")
            self.stats.append(
                TableStat(t.fqn, t.fqn, "extra_in_target", 0, len(t.columns), None, t.row_count_estimate)
            )
        for s, t in matched:
            before = len(self.out)
            self._table(s, t)
            new = self.out[before:]
            self.stats.append(
                TableStat(
                    s.fqn,
                    t.fqn,
                    "matched",
                    len(s.columns),
                    len(t.columns),
                    s.row_count_estimate,
                    t.row_count_estimate,
                    sum(1 for x in new if x.severity == E),
                    sum(1 for x in new if x.severity == W),
                )
            )
        if self.checks.types:
            self._collation(matched)
        if self.checks.code_objects:
            self._code_objects()
        if self.warehouse:
            self.f(
                I,
                Category.INDEX,
                "*",
                f"Target is a data warehouse ({self.tgt.service or self.tgt.engine}): "
                "indexes are not compared and missing PK/FK constraints are informational (not enforced).",
                rule="MV-WAREHOUSE",
            )
        self.stats.sort(key=lambda s: (s.status != "missing_in_target", -s.errors, -s.warnings, s.source))
        return self.out, self.stats

    # ------------------------------------------------------------------ per table
    def _table(self, s: Table, t: Table) -> None:
        cols, missing, extra = self.names.pair_columns(s, t)
        for c in missing:
            sev = W if c.is_computed else E
            self.f(
                sev,
                Category.COLUMN,
                f"{s.fqn}.{c.name}",
                "Computed column missing in target" if c.is_computed else "Column missing in target",
                _col(c),
                None,
                "Add the column or map it in `mapping.columns`.",
                "MV-COL-MISSING",
            )
        for c in extra:
            if not c.nullable and c.default is None and not c.is_identity and not c.is_computed:
                self.f(
                    W,
                    Category.COLUMN,
                    f"{t.fqn}.{c.name}",
                    "Target-only column is NOT NULL without a default: loads from the source will fail",
                    None,
                    _col(c),
                    "Give it a default or make it nullable.",
                    "MV-COL-EXTRA-NOTNULL",
                )
            else:
                self.f(
                    I,
                    Category.COLUMN,
                    f"{t.fqn}.{c.name}",
                    "Column exists only in target",
                    None,
                    _col(c),
                    rule="MV-COL-EXTRA",
                )
        for sc, tc in cols:
            self._column(s, sc, tc)
        if self.checks.constraints:
            self._keys(s, t)
            self._checks(s, t)
        if self.checks.indexes and not self.warehouse:
            self._indexes(s, t)

    def _column(self, s: Table, sc: Column, tc: Column) -> None:
        obj = f"{s.fqn}.{sc.name}"
        if self.checks.types:
            a, b = normalize(self.src.engine, sc), normalize(self.tgt.engine, tc)
            v = compare_types(a, b, self.tgt.engine, self.src.engine)
            if v.severity is not None:
                self.f(v.severity, Category.DATA_TYPE, obj, v.message, a.raw, b.raw, v.recommendation, v.rule)
        if self.checks.nullability:
            if not sc.nullable and tc.nullable:
                self.f(
                    W if not self.warehouse else I,
                    Category.NULLABILITY,
                    obj,
                    "NOT NULL relaxed to NULL on target",
                    "NOT NULL",
                    "NULL",
                    "Add NOT NULL on the target to keep the rule.",
                    "MV-NULL-RELAXED",
                )
            elif sc.nullable and not tc.nullable:
                self.f(
                    E,
                    Category.NULLABILITY,
                    obj,
                    "Target is NOT NULL but the source allows NULLs: loads can fail",
                    "NULL",
                    "NOT NULL",
                    "Check the source for NULLs, or relax the target.",
                    "MV-NULL-TIGHTENED",
                )
        if sc.is_identity and not _auto_generated(tc):
            self.f(
                W,
                Category.IDENTITY,
                obj,
                "Source identity/auto-number has no generator on the target",
                "IDENTITY",
                tc.default or "(none)",
                "Use GENERATED ... AS IDENTITY / a sequence default, then reset it past MAX(value).",
                "MV-IDENTITY-LOST",
            )
        elif sc.is_identity and _auto_generated(tc):
            self.f(
                I,
                Category.IDENTITY,
                obj,
                "Identity column: re-seed the target sequence past MAX(value) after load",
                "IDENTITY",
                tc.default or "IDENTITY",
                rule="MV-IDENTITY-RESEED",
            )
        if self.checks.defaults and not sc.is_identity:
            ds, dt = norm_default(sc.default), norm_default(tc.default)
            if ds is not None and dt is None and not _auto_generated(tc):
                self.f(
                    W,
                    Category.DEFAULT,
                    obj,
                    "Default value missing on target",
                    sc.default,
                    None,
                    "Recreate the default so inserts that omit the column still work.",
                    "MV-DEFAULT-MISSING",
                )
            elif ds is not None and dt is not None and ds != dt:
                self.f(
                    I,
                    Category.DEFAULT,
                    obj,
                    "Default expression differs",
                    sc.default,
                    tc.default,
                    rule="MV-DEFAULT-DIFF",
                )

    def _keys(self, s: Table, t: Table) -> None:
        n = self.names
        sev = I if self.warehouse else E
        if s.primary_key:
            spk = [n.key(c) for c in s.primary_key]
            tpk = [n.key(c) for c in t.primary_key]
            if not t.primary_key:
                self.f(
                    sev,
                    Category.PRIMARY_KEY,
                    s.fqn,
                    "Primary key missing in target",
                    s.primary_key,
                    None,
                    "Add the primary key: without it duplicates load silently.",
                    "MV-PK-MISSING",
                )
            elif spk != tpk:
                self.f(
                    sev,
                    Category.PRIMARY_KEY,
                    s.fqn,
                    "Primary key columns differ",
                    s.primary_key,
                    t.primary_key,
                    rule="MV-PK-DIFF",
                )
        elif t.primary_key:
            self.f(
                I,
                Category.PRIMARY_KEY,
                t.fqn,
                "Primary key exists only in target",
                None,
                t.primary_key,
                rule="MV-PK-EXTRA",
            )

        tf = {
            (
                tuple(n.key(c) for c in fk.columns),
                n.table_key(fk.ref_schema, fk.ref_table),
                tuple(n.key(c) for c in fk.ref_columns),
            ): fk
            for fk in t.foreign_keys
        }
        for fk in s.foreign_keys:
            k = (
                tuple(n.key(c) for c in fk.columns),
                n.ref_key(fk.ref_schema, fk.ref_table),
                tuple(n.key(c) for c in fk.ref_columns),
            )
            label = f"{fk.name} ({', '.join(fk.columns)}) -> {fk.ref_schema}.{fk.ref_table}"
            match = tf.get(k)
            if match is None:
                self.f(
                    sev,
                    Category.FOREIGN_KEY,
                    f"{s.fqn}",
                    f"Foreign key missing in target: {label}",
                    label,
                    None,
                    "Recreate the FK after the full load (or validate it with NOT VALID + VALIDATE).",
                    "MV-FK-MISSING",
                )
            elif _fk_rule(fk.on_delete) != _fk_rule(match.on_delete):
                self.f(
                    W,
                    Category.FOREIGN_KEY,
                    s.fqn,
                    f"ON DELETE rule differs for {fk.name}",
                    fk.on_delete,
                    match.on_delete,
                    rule="MV-FK-RULE",
                )

    def _indexes(self, s: Table, t: Table) -> None:
        n = self.names
        tidx = {(tuple(n.key(c) for c in i.columns), i.unique) for i in t.indexes if not i.primary}
        tcols = {tuple(n.key(c) for c in i.columns) for i in t.indexes}
        for i in s.indexes:
            if i.primary:
                continue
            cols = tuple(n.key(c) for c in i.columns)
            if (cols, i.unique) in tidx:
                continue
            if i.unique:
                self.f(
                    E,
                    Category.INDEX,
                    s.fqn,
                    f"Unique index/constraint missing in target: {i.name} ({', '.join(i.columns)})",
                    i.name,
                    None,
                    "Recreate it: without it the target accepts duplicates.",
                    "MV-UQ-MISSING",
                )
            elif cols not in tcols:
                self.f(
                    W,
                    Category.INDEX,
                    s.fqn,
                    f"Index missing in target: {i.name} ({', '.join(i.columns)})",
                    i.name,
                    None,
                    "Recreate it if queries depend on it.",
                    "MV-IDX-MISSING",
                )

    def _checks(self, s: Table, t: Table) -> None:
        if not s.checks:
            return
        tnames = {self.names.key(c.name) for c in t.checks}
        missing = [c for c in s.checks if self.names.key(c.name) not in tnames]
        if missing and len(t.checks) < len(s.checks):
            self.f(
                W,
                Category.CHECK,
                s.fqn,
                f"{len(s.checks) - len(t.checks)} check constraint(s) missing in target",
                [f"{c.name}: {c.expression}" for c in missing],
                [c.name for c in t.checks],
                "Port the business rules as CHECK constraints.",
                "MV-CHECK-MISSING",
            )

    # ------------------------------------------------------------------ database level
    def _collation(self, matched: list[tuple[Table, Table]]) -> None:
        if self.src.engine != "sqlserver" or self.tgt.engine not in (
            "postgres",
            "redshift",
            "oracle",
            "bigquery",
        ):
            return
        ci = [
            f"{s.fqn}.{c.name}" for s, _ in matched for c in s.columns if c.collation and "_CI" in c.collation
        ]
        if ci:
            self.f(
                W,
                Category.DATA_TYPE,
                "*",
                f"{len(ci)} source text column(s) use case-insensitive collation; the target compares "
                "case-sensitively, so WHERE, JOIN, GROUP BY and UNIQUE behave differently",
                ci[:5] + ([f"… and {len(ci) - 5} more"] if len(ci) > 5 else []),
                None,
                "Use a nondeterministic ICU collation / citext on the target, or normalise case in queries.",
                "MV-COLLATION-CI",
            )

    def _code_objects(self) -> None:
        n = self.names
        tgt_keys = {(o.kind, n.key(o.name)) for o in self.tgt.code_objects}
        tgt_fn = {n.key(o.name) for o in self.tgt.code_objects if o.kind in ("function", "procedure")}
        missing: Counter[str] = Counter()
        for o in self.src.code_objects:
            kind = o.kind
            key = n.key(o.name)
            found = (kind, key) in tgt_keys or (kind in ("function", "procedure") and key in tgt_fn)
            if found:
                continue
            note = _NO_EQUIVALENT.get((self.src.engine, kind))
            if note:
                self.f(
                    I,
                    Category.CODE_OBJECT,
                    o.fqn,
                    f"{kind.title()} not in target. {note}",
                    o.fqn,
                    None,
                    rule="MV-CODE-NOEQUIV",
                )
                continue
            missing[kind] += 1
            sev = I if kind == "sequence" else W
            self.f(
                sev,
                Category.CODE_OBJECT,
                o.fqn,
                f"{kind.title()} missing in target",
                o.fqn,
                None,
                "Convert it (AWS SCT / ora2pg / SSMA) or record it as retired.",
                "MV-CODE-MISSING",
            )
        src_kinds = Counter(o.kind for o in self.src.code_objects)
        tgt_kinds = Counter(o.kind for o in self.tgt.code_objects)
        self.code_summary = {
            k: {"source": src_kinds.get(k, 0), "target": tgt_kinds.get(k, 0), "missing": missing.get(k, 0)}
            for k in sorted(set(src_kinds) | set(tgt_kinds))
        }


# ---------------------------------------------------------------------- helpers
def _col(c: Column) -> str:
    size = ""
    if c.length not in (None, 0):
        size = "(max)" if c.length == -1 else f"({c.length})"
    elif c.precision is not None and c.data_type.lower() in ("decimal", "numeric", "number"):
        size = f"({c.precision},{c.scale or 0})"
    return f"{c.data_type}{size} {'NULL' if c.nullable else 'NOT NULL'}"


def _auto_generated(c: Column) -> bool:
    if c.is_identity:
        return True
    d = (c.default or "").lower()
    return any(k in d for k in ("nextval(", "identity", "auto_increment", ".nextval", "generate_uuid"))


def _fk_rule(r: str | None) -> str:
    r = (r or "NO ACTION").upper().replace("_", " ")
    return "NO ACTION" if r == "RESTRICT" else r


_NOW = {
    "getdate()",
    "sysdatetime()",
    "current_timestamp",
    "now()",
    "sysdate",
    "systimestamp",
    "localtimestamp",
    "current_timestamp()",
    "getutcdate()",
    "sysutcdatetime()",
    "transaction_timestamp()",
    "statement_timestamp()",
    "clock_timestamp()",
    "current_datetime()",
    "current_timestamp(6)",
    "sysdatetimeoffset()",
    "now(6)",
}
_UUID = {
    "newid()",
    "newsequentialid()",
    "gen_random_uuid()",
    "uuid_generate_v4()",
    "sys_guid()",
    "uuid()",
    "generate_uuid()",
}
_TODAY = {"current_date", "cast(getdate() as date)", "trunc(sysdate)", "curdate()", "current_date()"}


def norm_default(v: str | None) -> str | None:
    """Reduce engine-specific default spellings to a comparable token."""
    if v is None:
        return None
    s = v.strip().lower()
    if s in ("", "null"):
        return None
    while s.startswith("(") and s.endswith(")") and _balanced(s[1:-1]):
        s = s[1:-1].strip()
    s = re.sub(r"::[\w\s]+(\(\d+(,\s*\d+)?\))?(\[\])?", "", s).strip()  # postgres casts
    if s.startswith("n'"):
        s = s[1:]
    if s in _NOW:
        return "<now>"
    if s in _UUID:
        return "<uuid>"
    if s in _TODAY:
        return "<today>"
    if s in ("true", "'1'", "b'1'"):
        return "1"
    if s in ("false", "'0'", "b'0'"):
        return "0"
    if len(s) >= 2 and s[0] == s[-1] == "'":
        s = s[1:-1]
    try:
        num = float(s)
        return repr(int(num)) if num.is_integer() else repr(num)
    except ValueError:
        return s


def _balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        depth += ch == "("
        depth -= ch == ")"
        if depth < 0:
            return False
    return depth == 0


def compare_schema(
    src: Snapshot, tgt: Snapshot, mapping: Mapping, checks: Checks, result: Result
) -> SchemaComparator:
    cmp = SchemaComparator(src, tgt, mapping, checks)
    findings, stats = cmp.run()
    result.extend(findings)
    result.tables = stats
    result.metadata["code_objects"] = getattr(cmp, "code_summary", {})
    return cmp
