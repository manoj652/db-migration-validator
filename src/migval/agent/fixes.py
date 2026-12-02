"""Draft target-side fix DDL for a finding: deterministic, reviewable, never executed here.

Each fix carries:

* ``statements``: the DDL a human approves (``migval agent apply --approve``);
* ``prechecks``: ``SELECT COUNT(*)`` queries that must return 0 before the DDL can work
  (NULLs before NOT NULL, orphans before a FK, duplicates before a unique index ...);
* ``rollback``: how to undo it;
* ``ops``: a structured form of the change, used to re-validate against a simulated
  target snapshot without touching any database.

Supported targets: PostgreSQL family (Aurora / RDS / Cloud SQL / AlloyDB / Azure Flexible),
SQL Server family (Azure SQL / RDS) and MySQL. Anything else, or a finding DDL cannot fix
(residency, encryption, code objects, data drift), gets a ticket instead.
"""

from __future__ import annotations

import copy
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ..compare.naming import NameMatcher
from ..findings import Finding
from ..models import CheckConstraint, Column, ForeignKey, Index, Snapshot, Table
from ..types import normalize, suggest_type
from .risk import finding_id

PG = "postgres"
SUPPORTED = {"postgres", "sqlserver", "mysql"}

# Why a rule gets a ticket rather than DDL.
NOT_DDL: dict[str, str] = {
    "MV-RESIDENCY": "Residency is fixed by re-provisioning in an approved region, not by DDL.",
    "MV-RESIDENCY-UNKNOWN": "Record the target region in the config so residency can be verified.",
    "MV-ENCRYPTION-LOST": "Re-encrypt or tokenise the column (KMS / pgcrypto / vault tokenisation): "
    "needs a key-management design, not a column DDL.",
    "MV-PCI-PAN-CLEAR": "Confirm tokenisation or column encryption with the card-data owner.",
    "MV-COLLATION-CI": "Case-insensitive matching needs a collation / citext decision per column.",
    "MV-CODE-MISSING": "Convert the code object (AWS SCT / SSMA / ora2pg) and review it.",
    "MV-TYPE-FRACTIONAL": "The target type has no more fractional digits: accept and record the risk.",
    "MV-TYPE-UNBOUNDED": "Profile the data first: the right type depends on the values present.",
    "MV-ROWCOUNT": "Data drift: re-run the load for the table, then re-validate.",
    "MV-RECON-MISMATCH": "Control totals differ: investigate the load, not the schema.",
    "MV-RECON-GROUP-MISSING": "Control totals differ: investigate the load, not the schema.",
    "MV-RECON-ERROR": "Reconciliation could not run: fix the config or permissions.",
    "MV-SAMPLE-DIFF": "Row values differ: investigate the load / transformation.",
    "MV-SAMPLE-MISSING": "Rows missing: re-run the load for the table.",
    "MV-DATA-ERROR": "A data check query failed: check permissions and the column mapping.",
}


@dataclass
class Fix:
    id: str
    finding_id: str
    rule: str
    object: str
    title: str
    dialect: str
    target_table: str
    statements: list[str]
    rollback: list[str] = field(default_factory=list)
    prechecks: list[str] = field(default_factory=list)
    ops: list[dict[str, Any]] = field(default_factory=list)
    destructive: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def sql(self, run_id: str | None = None) -> str:
        lines = [
            f"-- {self.id}: {self.title}",
            f"-- finding {self.finding_id} {self.rule} on {self.object}",
            f"-- target {self.dialect}: {self.target_table}",
            "-- PROPOSAL drafted by `migval agent`" + (f" (run {run_id})" if run_id else "") + ".",
            "-- Not executed. Needs human approval: migval agent apply --approve " + self.id,
        ]
        if self.destructive:
            lines.append("-- DESTRUCTIVE: removes data. Needs --confirm-destructive and data-owner sign-off.")
        for n in self.notes:
            lines.append(f"-- note: {n}")
        if self.prechecks:
            lines.append("--")
            lines.append("-- Pre-checks (each must return 0):")
            lines += [f"--   {p}" for p in self.prechecks]
        lines.append("")
        lines += self.statements
        if self.rollback:
            lines.append("")
            lines.append("-- Rollback:")
            lines += [f"--   {r}" for r in self.rollback]
        return "\n".join(lines) + "\n"


class FixError(ValueError):
    pass


def fix_id(fid: str) -> str:
    return "FIX-" + fid.removeprefix("F-")


# --------------------------------------------------------------------------- dialect helpers
class Dialect:
    def __init__(self, engine: str):
        self.engine = engine

    def q(self, name: str) -> str:
        if self.engine == "sqlserver":
            return f"[{name}]"
        if self.engine == "mysql":
            return f"`{name}`"
        return name if re.fullmatch(r"[a-z_][a-z0-9_$]*", name) else '"' + name.replace('"', '""') + '"'

    def t(self, table: Table) -> str:
        return f"{self.q(table.schema)}.{self.q(table.name)}"

    def cols(self, names: list[str]) -> str:
        return ", ".join(self.q(c) for c in names)


def _fmt_type(c: Column) -> str:
    t = c.data_type
    tl = t.lower()
    if c.scale is not None and tl in ("timestamp with time zone", "timestamp without time zone"):
        return f"timestamp({c.scale}) {tl[len('timestamp ') :]}"
    if c.scale is not None and tl in ("time with time zone", "time without time zone"):
        return f"time({c.scale}) {tl[len('time ') :]}"
    if c.precision is not None and tl in ("numeric", "decimal", "number"):
        return f"{t}({c.precision},{c.scale or 0})"
    if c.length is not None and c.length != 0:
        return f"{t}({'max' if c.length == -1 else c.length})"
    if c.scale is not None and ("timestamp" in tl or tl.startswith("time") or tl == "datetime2"):
        return f"{t}({c.scale})"
    return t


_TYPE_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 _]*?)\s*(?:\(\s*(\w+)\s*(?:,\s*(\d+)\s*)?\))?\s*$")


def column_patch(type_str: str) -> dict[str, Any]:
    """Parse a suggested type like numeric(19,4) / varchar(20) / timestamptz(6) into Column fields."""
    m = _TYPE_RE.match(type_str)
    if not m:
        raise FixError(f"cannot parse type {type_str!r}")
    name, a, b = m.group(1).strip(), m.group(2), m.group(3)
    patch: dict[str, Any] = {"data_type": name, "length": None, "precision": None, "scale": None}
    nl = name.lower()
    if a is None:
        return patch
    if nl in ("numeric", "decimal", "number"):
        patch.update(precision=int(a), scale=int(b or 0))
    elif "time" in nl or nl == "datetime2" or nl == "datetimeoffset":
        patch["scale"] = int(a)
    else:
        patch["length"] = -1 if a.lower() == "max" else int(a)
    return patch


def _translate_check(expr: str, src_t: Table, tgt_t: Table, names: NameMatcher, d: Dialect) -> str:
    """Rewrite column references in a source CHECK expression to target column names."""
    mapping = {}
    for sc in src_t.columns:
        tc = _tcol(src_t, sc, tgt_t, names)
        if tc is not None:
            mapping[sc.name.lower()] = tc.name
    out, i = [], 0
    s = expr.strip()
    while s.startswith("(") and s.endswith(")") and _balanced(s[1:-1]):
        s = s[1:-1].strip()
    tokens = re.finditer(r"'(?:[^']|'')*'|\[[^\]]+\]|\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_$#]*|.", s, re.S)
    for m in tokens:
        tok = m.group(0)
        if tok.startswith("'"):
            out.append(tok)
            continue
        bare = tok[1:-1] if tok[:1] in '["' else tok
        tgt = mapping.get(bare.lower())
        out.append(d.q(tgt) if tgt else tok)
        i += 1
    return "".join(out)


def _balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        depth += ch == "("
        depth -= ch == ")"
        if depth < 0:
            return False
    return depth == 0


def _tcol(s: Table, sc: Column, t: Table, names: NameMatcher) -> Column | None:
    key = names.column_key(s, sc)
    return next((c for c in t.columns if names.key(c.name) == key), None)


# --------------------------------------------------------------------------- the builder
class FixBuilder:
    def __init__(self, src: Snapshot, tgt: Snapshot, names: NameMatcher):
        self.src, self.tgt, self.names = src, tgt, names
        self.engine = tgt.engine
        self.d = Dialect(tgt.engine)
        self.pg = tgt.engine == PG

    # ---- lookups
    def _src_table(self, obj: str) -> tuple[Table, Column | None]:
        parts = obj.split(".")
        for n in (len(parts), len(parts) - 1):
            fqn = ".".join(parts[:n]).lower()
            t = next((x for x in self.src.tables if x.fqn.lower() == fqn), None)
            if t:
                col = t.column(parts[n]) if n < len(parts) else None
                return t, col
        raise FixError(f"{obj} is not a source table or column in the snapshot")

    def _tgt_table(self, s: Table) -> Table | None:
        key = self.names.target_key_for(s)
        return next((t for t in self.tgt.tables if self.names.table_key(t.schema, t.name) == key), None)

    def _pair(self, obj: str) -> tuple[Table, Table, Column | None, Column | None]:
        s, sc = self._src_table(obj)
        t = self._tgt_table(s)
        if t is None:
            raise FixError(f"{s.fqn} has no target table")
        tc = _tcol(s, sc, t, self.names) if sc else None
        return s, t, sc, tc

    def _cname(self, name: str) -> str:
        return self.names.key(name) if self.pg else name

    # ---- entry point
    def build(self, f: Finding) -> Fix:
        rule = f.rule or ""
        if rule in NOT_DDL:
            raise FixError(NOT_DDL[rule])
        if self.engine not in SUPPORTED:
            raise FixError(f"DDL drafting is not supported for {self.engine} targets yet: raise a ticket.")
        fn = {
            "MV-TYPE-SCALE": self._retype,
            "MV-TYPE-NARROW": self._retype,
            "MV-TYPE-LENGTH": self._retype,
            "MV-TYPE-PRECISION": self._retype,
            "MV-TYPE-MISMATCH": self._retype,
            "MV-TYPE-TZ": self._retype,
            "MV-TYPE-TIME-DROPPED": self._retype,
            "MV-TYPE-RANGE": self._retype,
            "MV-TYPE-UNICODE": self._retype,
            "MV-TYPE-LOSSY": self._retype,
            "MV-NULL-RELAXED": self._set_not_null,
            "MV-NULL-TIGHTENED": self._drop_not_null,
            "MV-FK-MISSING": self._fk,
            "MV-UQ-MISSING": self._index,
            "MV-IDX-MISSING": self._index,
            "MV-PK-MISSING": self._pk,
            "MV-CHECK-MISSING": self._checks,
            "MV-IDENTITY-LOST": self._identity,
            "MV-IDENTITY-RESEED": self._reseed,
            "MV-TBL-MISSING": self._create_table,
            "MV-COL-MISSING": self._add_column,
            "MV-PCI-SAD-STORED": self._drop_sad,
        }.get(rule)
        if fn is None:
            raise FixError(f"No DDL template for {rule}: raise a ticket.")
        fid = finding_id(f)
        fix = fn(f)
        fix.id, fix.finding_id, fix.rule, fix.object, fix.dialect = (
            fix_id(fid),
            fid,
            rule,
            f.object,
            self.engine,
        )
        return fix

    def _new(self, title: str, table: Table, statements: list[str], **kw: Any) -> Fix:
        return Fix("", "", "", "", title, "", table.fqn, statements, **kw)

    # ---- column type
    def _retype(self, f: Finding) -> Fix:
        s, t, sc, tc = self._pair(f.object)
        if sc is None or tc is None:
            raise FixError(f"{f.object}: column not found on both sides")
        canon = normalize(self.src.engine, sc)
        new = suggest_type(canon, self.engine)
        if not new:
            raise FixError(f"No safe {self.engine} type holds {sc.data_type}: raise a ticket.")
        tbl, col, old = self.d.t(t), self.d.q(tc.name), _fmt_type(tc)
        notes = []
        if self.pg:
            using = f"{col}::{new}"
            if f.rule == "MV-TYPE-TZ":
                using = f"{col} AT TIME ZONE 'UTC'"
                notes.append("Assumes the loaded timestamps are UTC; confirm the offset the load applied.")
            stmt = f"ALTER TABLE {tbl} ALTER COLUMN {col} TYPE {new} USING {using};"
            back = f"ALTER TABLE {tbl} ALTER COLUMN {col} TYPE {old};"
        elif self.engine == "sqlserver":
            nn = " NULL" if tc.nullable else " NOT NULL"
            stmt = f"ALTER TABLE {tbl} ALTER COLUMN {col} {new}{nn};"
            back = f"ALTER TABLE {tbl} ALTER COLUMN {col} {old}{nn};"
        else:
            nn = "" if tc.nullable else " NOT NULL"
            stmt = f"ALTER TABLE {tbl} MODIFY COLUMN {col} {new}{nn};"
            back = f"ALTER TABLE {tbl} MODIFY COLUMN {col} {old}{nn};"
        if f.rule in ("MV-TYPE-SCALE", "MV-TYPE-NARROW", "MV-TYPE-LENGTH", "MV-TYPE-TIME-DROPPED"):
            notes.append(
                "Widening the column does not bring back digits or characters already cut: "
                "reload the column from the source after the change."
            )
        if f.rule == "MV-TYPE-PRECISION":
            notes.append("Approximate values already loaded must be reloaded from the source.")
        return self._new(
            f"Change {t.fqn}.{tc.name} from {old} to {new}",
            t,
            [stmt],
            rollback=[back],
            ops=[{"op": "alter_type", "table": t.fqn, "column": tc.name, "type": new}],
            notes=notes,
        )

    # ---- nullability
    def _set_not_null(self, f: Finding) -> Fix:
        s, t, sc, tc = self._pair(f.object)
        if tc is None:
            raise FixError(f"{f.object}: target column not found")
        tbl, col = self.d.t(t), self.d.q(tc.name)
        if self.pg:
            stmt, back = (
                f"ALTER TABLE {tbl} ALTER COLUMN {col} SET NOT NULL;",
                f"ALTER TABLE {tbl} ALTER COLUMN {col} DROP NOT NULL;",
            )
        elif self.engine == "sqlserver":
            stmt = f"ALTER TABLE {tbl} ALTER COLUMN {col} {_fmt_type(tc)} NOT NULL;"
            back = f"ALTER TABLE {tbl} ALTER COLUMN {col} {_fmt_type(tc)} NULL;"
        else:
            stmt = f"ALTER TABLE {tbl} MODIFY COLUMN {col} {_fmt_type(tc)} NOT NULL;"
            back = f"ALTER TABLE {tbl} MODIFY COLUMN {col} {_fmt_type(tc)} NULL;"
        return self._new(
            f"Restore NOT NULL on {t.fqn}.{tc.name}",
            t,
            [stmt],
            rollback=[back],
            prechecks=[f"SELECT COUNT(*) FROM {tbl} WHERE {col} IS NULL;"],
            ops=[{"op": "nullable", "table": t.fqn, "column": tc.name, "nullable": False}],
        )

    def _drop_not_null(self, f: Finding) -> Fix:
        s, t, sc, tc = self._pair(f.object)
        if tc is None:
            raise FixError(f"{f.object}: target column not found")
        tbl, col = self.d.t(t), self.d.q(tc.name)
        if self.pg:
            stmt = f"ALTER TABLE {tbl} ALTER COLUMN {col} DROP NOT NULL;"
            back = f"ALTER TABLE {tbl} ALTER COLUMN {col} SET NOT NULL;"
        elif self.engine == "sqlserver":
            stmt = f"ALTER TABLE {tbl} ALTER COLUMN {col} {_fmt_type(tc)} NULL;"
            back = f"ALTER TABLE {tbl} ALTER COLUMN {col} {_fmt_type(tc)} NOT NULL;"
        else:
            stmt = f"ALTER TABLE {tbl} MODIFY COLUMN {col} {_fmt_type(tc)} NULL;"
            back = f"ALTER TABLE {tbl} MODIFY COLUMN {col} {_fmt_type(tc)} NOT NULL;"
        return self._new(
            f"Allow NULL on {t.fqn}.{tc.name} like the source",
            t,
            [stmt],
            rollback=[back],
            ops=[{"op": "nullable", "table": t.fqn, "column": tc.name, "nullable": True}],
            notes=["Or keep NOT NULL and clean the NULLs at the source: a business decision."],
        )

    # ---- keys
    def _fk(self, f: Finding) -> Fix:
        s, t, _, _ = self._pair(f.object)
        label = str(f.source or f.message)
        fk = next((k for k in s.foreign_keys if label.startswith(k.name + " ") or k.name in label), None)
        if fk is None:
            raise FixError(f"Foreign key not found on {s.fqn}")
        ref_s = next(
            (
                x
                for x in self.src.tables
                if x.schema.lower() == fk.ref_schema.lower() and x.name.lower() == fk.ref_table.lower()
            ),
            None,
        )
        if ref_s is None:
            raise FixError(f"Referenced table {fk.ref_schema}.{fk.ref_table} not in the source snapshot")
        ref_t = self._tgt_table(ref_s)
        if ref_t is None:
            raise FixError(f"Referenced table {ref_s.fqn} is missing on the target: create it first")
        cols = [self._map_col(s, t, c) for c in fk.columns]
        rcols = [self._map_col(ref_s, ref_t, c) for c in fk.ref_columns]
        name = self._cname(fk.name)
        tbl, rtbl = self.d.t(t), self.d.t(ref_t)
        on_delete = f" ON DELETE {fk.on_delete}" if fk.on_delete and fk.on_delete != "NO ACTION" else ""
        add = f"ALTER TABLE {tbl} ADD CONSTRAINT {self.d.q(name)} FOREIGN KEY ({self.d.cols(cols)}) REFERENCES {rtbl} ({self.d.cols(rcols)}){on_delete}"
        if self.pg:
            stmts = [add + " NOT VALID;", f"ALTER TABLE {tbl} VALIDATE CONSTRAINT {self.d.q(name)};"]
        elif self.engine == "sqlserver":
            stmts = [add.replace("ADD CONSTRAINT", "WITH CHECK ADD CONSTRAINT", 1) + ";"]
        else:
            stmts = [add + ";"]
        join = " AND ".join(f"c.{self.d.q(a)} = p.{self.d.q(b)}" for a, b in zip(cols, rcols, strict=True))
        notnull = " AND ".join(f"c.{self.d.q(a)} IS NOT NULL" for a in cols)
        orphans = (
            f"SELECT COUNT(*) FROM {tbl} c LEFT JOIN {rtbl} p ON {join} "
            f"WHERE {notnull} AND p.{self.d.q(rcols[0])} IS NULL;"
        )
        drop = (
            f"ALTER TABLE {tbl} DROP FOREIGN KEY {self.d.q(name)};"
            if self.engine == "mysql"
            else f"ALTER TABLE {tbl} DROP CONSTRAINT {self.d.q(name)};"
        )
        return self._new(
            f"Recreate foreign key {name} on {t.fqn}",
            t,
            stmts,
            rollback=[drop],
            prechecks=[orphans],
            ops=[
                {
                    "op": "add_fk",
                    "table": t.fqn,
                    "name": name,
                    "columns": cols,
                    "ref_schema": ref_t.schema,
                    "ref_table": ref_t.name,
                    "ref_columns": rcols,
                    "on_delete": fk.on_delete,
                }
            ],
            notes=["Validated as a separate step so the table is not locked for the full scan."]
            if self.pg
            else [],
        )

    def _map_col(self, s: Table, t: Table, name: str) -> str:
        sc = s.column(name)
        tc = _tcol(s, sc, t, self.names) if sc else None
        if tc is None:
            raise FixError(f"Column {s.fqn}.{name} has no target counterpart")
        return tc.name

    def _index(self, f: Finding) -> Fix:
        s, t, _, _ = self._pair(f.object)
        iname = str(f.source or "")
        idx = next((i for i in s.indexes if i.name == iname), None) or next(
            (i for i in s.indexes if i.name in f.message), None
        )
        if idx is None:
            raise FixError(f"Index not found on {s.fqn}")
        cols = [self._map_col(s, t, c) for c in idx.columns]
        name = self._cname(idx.name)
        tbl = self.d.t(t)
        kind = "UNIQUE INDEX" if idx.unique else "INDEX"
        stmt = f"CREATE {kind} {self.d.q(name)} ON {tbl} ({self.d.cols(cols)});"
        prechecks = []
        if idx.unique:
            g = self.d.cols(cols)
            prechecks.append(
                f"SELECT COUNT(*) FROM (SELECT {g} FROM {tbl} GROUP BY {g} HAVING COUNT(*) > 1) d;"
            )
        if self.pg:
            drop = f"DROP INDEX {self.d.q(t.schema)}.{self.d.q(name)};"
        else:
            drop = f"DROP INDEX {self.d.q(name)} ON {tbl};"
        return self._new(
            f"Recreate {'unique ' if idx.unique else ''}index {name} on {t.fqn}",
            t,
            [stmt],
            rollback=[drop],
            prechecks=prechecks,
            ops=[{"op": "add_index", "table": t.fqn, "name": name, "columns": cols, "unique": idx.unique}],
            notes=["On a busy table use CREATE INDEX CONCURRENTLY (outside a transaction)."]
            if self.pg
            else [],
        )

    def _pk(self, f: Finding) -> Fix:
        s, t, _, _ = self._pair(f.object)
        cols = [self._map_col(s, t, c) for c in s.primary_key]
        tbl, g = self.d.t(t), self.d.cols(cols)
        name = self._cname(s.primary_key_name or f"pk_{t.name}")
        return self._new(
            f"Add primary key on {t.fqn}",
            t,
            [f"ALTER TABLE {tbl} ADD CONSTRAINT {self.d.q(name)} PRIMARY KEY ({g});"],
            rollback=[f"ALTER TABLE {tbl} DROP CONSTRAINT {self.d.q(name)};"],
            prechecks=[
                f"SELECT COUNT(*) FROM (SELECT {g} FROM {tbl} GROUP BY {g} HAVING COUNT(*) > 1) d;",
                f"SELECT COUNT(*) FROM {tbl} WHERE "
                + " OR ".join(f"{self.d.q(c)} IS NULL" for c in cols)
                + ";",
            ],
            ops=[{"op": "add_pk", "table": t.fqn, "name": name, "columns": cols}],
        )

    def _checks(self, f: Finding) -> Fix:
        s, t, _, _ = self._pair(f.object)
        have = {self.names.key(c.name) for c in t.checks}
        missing = [c for c in s.checks if self.names.key(c.name) not in have]
        if not missing:
            raise FixError(f"No missing CHECK constraint on {s.fqn}")
        tbl = self.d.t(t)
        stmts, back, pre, ops = [], [], [], []
        for c in missing:
            name = self._cname(c.name)
            expr = _translate_check(c.expression, s, t, self.names, self.d)
            if self.pg:
                stmts += [
                    f"ALTER TABLE {tbl} ADD CONSTRAINT {self.d.q(name)} CHECK ({expr}) NOT VALID;",
                    f"ALTER TABLE {tbl} VALIDATE CONSTRAINT {self.d.q(name)};",
                ]
            else:
                stmts.append(f"ALTER TABLE {tbl} ADD CONSTRAINT {self.d.q(name)} CHECK ({expr});")
            back.append(f"ALTER TABLE {tbl} DROP CONSTRAINT {self.d.q(name)};")
            pre.append(f"SELECT COUNT(*) FROM {tbl} WHERE NOT ({expr});")
            ops.append({"op": "add_check", "table": t.fqn, "name": name, "expression": expr})
        return self._new(
            f"Port {len(missing)} CHECK constraint(s) to {t.fqn}",
            t,
            stmts,
            rollback=back,
            prechecks=pre,
            ops=ops,
            notes=["Expression translated from the source dialect: review it before approving."],
        )

    # ---- identity
    def _identity(self, f: Finding) -> Fix:
        s, t, sc, tc = self._pair(f.object)
        if tc is None:
            raise FixError(f"{f.object}: target column not found")
        if not self.pg:
            raise FixError(
                f"Adding an identity to an existing column on {self.engine} needs a table rebuild: "
                "raise a ticket."
            )
        tbl, col = self.d.t(t), self.d.q(tc.name)
        return self._new(
            f"Restore identity on {t.fqn}.{tc.name} and re-seed past MAX",
            t,
            [
                f"ALTER TABLE {tbl} ALTER COLUMN {col} ADD GENERATED BY DEFAULT AS IDENTITY;",
                self._setval(t, tc),
            ],
            rollback=[f"ALTER TABLE {tbl} ALTER COLUMN {col} DROP IDENTITY IF EXISTS;"],
            prechecks=[f"SELECT COUNT(*) FROM {tbl} WHERE {col} IS NULL;"],
            ops=[{"op": "identity", "table": t.fqn, "column": tc.name}],
            notes=["BY DEFAULT keeps the migrated ids; the setval moves the generator past them."],
        )

    def _setval(self, t: Table, tc: Column) -> str:
        tbl, col = self.d.t(t), self.d.q(tc.name)
        return (
            f"SELECT setval(pg_get_serial_sequence('{tbl}', '{tc.name}'), "
            f"COALESCE((SELECT MAX({col}) FROM {tbl}), 0) + 1, false);"
        )

    def _reseed(self, f: Finding) -> Fix:
        s, t, sc, tc = self._pair(f.object)
        if tc is None:
            raise FixError(f"{f.object}: target column not found")
        tbl, col = self.d.t(t), self.d.q(tc.name)
        if self.pg:
            stmt = self._setval(t, tc)
        elif self.engine == "sqlserver":
            stmt = f"DECLARE @m bigint = (SELECT ISNULL(MAX({col}), 0) FROM {tbl}); DBCC CHECKIDENT ('{tbl}', RESEED, @m);"
        else:
            stmt = f"-- MySQL: ALTER TABLE {tbl} AUTO_INCREMENT = <MAX({col}) + 1>;"
        return self._new(f"Re-seed identity on {t.fqn}.{tc.name}", t, [stmt], ops=[])

    # ---- tables and columns
    def _create_table(self, f: Finding) -> Fix:
        s, _ = self._src_table(f.object)
        schema = self.names.target_schema(s.schema)
        tname = self._cname(s.name)
        t = Table(schema=schema, name=tname)
        defs, cols = [], []
        for c in sorted(s.columns, key=lambda c: c.ordinal):
            typ = suggest_type(normalize(self.src.engine, c), self.engine)
            if typ is None:
                raise FixError(f"No {self.engine} type for {s.fqn}.{c.name} ({c.data_type})")
            name = self._cname(c.name)
            ident = ""
            if c.is_identity:
                ident = (
                    " GENERATED BY DEFAULT AS IDENTITY"
                    if self.pg
                    else (" IDENTITY(1,1)" if self.engine == "sqlserver" else " AUTO_INCREMENT")
                )
            default = None if c.is_identity else self._default(c.default)
            dflt = f" DEFAULT {default}" if default else ""
            defs.append(f"  {self.d.q(name)} {typ}{ident}{dflt}{'' if c.nullable else ' NOT NULL'}")
            cols.append(
                {
                    "name": name,
                    "type": typ,
                    "nullable": c.nullable,
                    "identity": c.is_identity,
                    "default": default,
                }
            )
        pk = [self._cname(c) for c in s.primary_key]
        if pk:
            defs.append(f"  PRIMARY KEY ({self.d.cols(pk)})")
        tbl = self.d.t(t)
        return self._new(
            f"Create missing table {schema}.{tname}",
            t,
            [f"CREATE TABLE {tbl} (\n" + ",\n".join(defs) + "\n);"],
            rollback=[f"DROP TABLE {tbl};"],
            ops=[{"op": "create_table", "schema": schema, "name": tname, "columns": cols, "primary_key": pk}],
            notes=[
                "Then load it from the source and re-run validation.",
                "Indexes, FKs and checks of the source table are separate fixes after the load.",
            ],
        )

    def _default(self, raw: str | None) -> str | None:
        """Port a source default when it has a clear meaning on the target; else leave it out."""
        from ..compare.schema import norm_default

        v = norm_default(raw)
        if v is None:
            return None
        known = {
            "postgres": {
                "<now>": "CURRENT_TIMESTAMP",
                "<today>": "CURRENT_DATE",
                "<uuid>": "gen_random_uuid()",
            },
            "sqlserver": {
                "<now>": "SYSUTCDATETIME()",
                "<today>": "CAST(GETDATE() AS date)",
                "<uuid>": "NEWID()",
            },
            "mysql": {"<now>": "CURRENT_TIMESTAMP", "<today>": "(CURRENT_DATE)", "<uuid>": "(UUID())"},
        }[self.engine]
        if v == "<now>" and "utc" in (raw or "").lower() and self.pg:
            return "(now() AT TIME ZONE 'utc')"  # SYSUTCDATETIME / GETUTCDATE into a timestamp column
        if v in known:
            return known[v]
        if re.fullmatch(r"-?\d+(\.\d+)?", v):
            return v
        lit = (raw or "").strip()
        while lit.startswith("(") and lit.endswith(")") and _balanced(lit[1:-1]):
            lit = lit[1:-1].strip()
        lit = lit[1:] if lit[:2].upper() == "N'" else lit
        if re.fullmatch(r"'(?:[^']|'')*'", lit):
            return lit
        return None

    def _add_column(self, f: Finding) -> Fix:
        s, t, sc, _ = self._pair(f.object)
        if sc is None:
            raise FixError(f"{f.object}: source column not found")
        typ = suggest_type(normalize(self.src.engine, sc), self.engine)
        if typ is None:
            raise FixError(f"No {self.engine} type for {f.object}")
        name = self._cname(sc.name)
        tbl = self.d.t(t)
        return self._new(
            f"Add missing column {t.fqn}.{name}",
            t,
            [
                f"ALTER TABLE {tbl} ADD {'COLUMN ' if self.engine != 'sqlserver' else ''}{self.d.q(name)} {typ};"
            ],
            rollback=[f"ALTER TABLE {tbl} DROP COLUMN {self.d.q(name)};"],
            ops=[
                {
                    "op": "add_column",
                    "table": t.fqn,
                    "column": {"name": name, "type": typ, "nullable": sc.nullable},
                }
            ],
            notes=["Added as nullable; backfill from the source, then apply the NOT NULL fix if needed."]
            if not sc.nullable
            else [],
        )

    # ---- PCI
    def _drop_sad(self, f: Finding) -> Fix:
        s, t, sc, tc = self._pair(f.object)
        if tc is None:
            raise FixError("The card security code column is not on the target: nothing to drop.")
        tbl, col = self.d.t(t), self.d.q(tc.name)
        return self._new(
            f"Remove stored card security code {t.fqn}.{tc.name} (PCI DSS 3.3.1)",
            t,
            [f"ALTER TABLE {tbl} DROP COLUMN {col};"],
            rollback=[
                f"ALTER TABLE {tbl} ADD COLUMN {col} {_fmt_type(tc)};  -- column only: the data is gone by design"
            ],
            ops=[{"op": "drop_column", "table": t.fqn, "column": tc.name}],
            destructive=True,
            notes=[
                "PCI DSS forbids keeping CVV/CVC after authorisation. Also purge it from the source, "
                "backups and the migration staging area.",
            ],
        )


# --------------------------------------------------------------------------- simulation
def apply_ops(snapshot: Snapshot, ops: list[dict[str, Any]]) -> Snapshot:
    """Apply fix ops to a copy of the target snapshot: what the schema would look like after approval."""
    snap = copy.deepcopy(snapshot)

    def table(fqn: str) -> Table:
        t = next((x for x in snap.tables if x.fqn.lower() == fqn.lower()), None)
        if t is None:
            raise FixError(f"simulate: no table {fqn}")
        return t

    for op in ops:
        kind = op["op"]
        if kind == "create_table":
            t = Table(schema=op["schema"], name=op["name"], primary_key=list(op["primary_key"]))
            for i, c in enumerate(op["columns"], 1):
                col = Column(
                    name=c["name"],
                    data_type="",
                    ordinal=i,
                    nullable=c["nullable"],
                    is_identity=c["identity"],
                    default=c.get("default"),
                )
                for k, v in column_patch(c["type"]).items():
                    setattr(col, k, v)
                t.columns.append(col)
            snap.tables.append(t)
            continue
        t = table(op["table"])
        if kind == "alter_type":
            c = t.column(op["column"])
            for k, v in column_patch(op["type"]).items():
                setattr(c, k, v)
        elif kind == "nullable":
            t.column(op["column"]).nullable = op["nullable"]
        elif kind == "add_fk":
            t.foreign_keys.append(
                ForeignKey(
                    op["name"],
                    list(op["columns"]),
                    op["ref_schema"],
                    op["ref_table"],
                    list(op["ref_columns"]),
                    op.get("on_delete"),
                )
            )
        elif kind == "add_index":
            t.indexes.append(Index(op["name"], list(op["columns"]), unique=op["unique"]))
        elif kind == "add_pk":
            t.primary_key = list(op["columns"])
            t.primary_key_name = op["name"]
        elif kind == "add_check":
            t.checks.append(CheckConstraint(op["name"], op["expression"]))
        elif kind == "identity":
            t.column(op["column"]).is_identity = True
        elif kind == "add_column":
            c = op["column"]
            col = Column(name=c["name"], data_type="", ordinal=len(t.columns) + 1, nullable=c["nullable"])
            for k, v in column_patch(c["type"]).items():
                setattr(col, k, v)
            t.columns.append(col)
        elif kind == "drop_column":
            t.columns = [c for c in t.columns if c.name.lower() != op["column"].lower()]
        else:
            raise FixError(f"simulate: unknown op {kind}")
    return snap
