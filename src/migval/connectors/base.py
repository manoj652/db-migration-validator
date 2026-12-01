"""Connector contract shared by every engine.

A connector does two jobs:

1. **Catalog capture**: each engine returns flat rows from its system catalog
   (``_tables``, ``_columns``, ``_indexes`` ...). :meth:`Connector.snapshot`
   assembles them into an engine-neutral :class:`~migval.models.Snapshot`.
2. **Data access**: row counts, column profiles and keyed row fetches, with
   engine-specific quoting, placeholders and aggregate SQL.
"""

from __future__ import annotations

import fnmatch
import hashlib
from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from typing import Any

from ..config import Connection, Scope
from ..governance import detect_region
from ..models import CheckConstraint, CodeObject, Column, ForeignKey, Index, Snapshot, Table
from ..types import Canon

Row = dict[str, Any]


class ConnectorError(RuntimeError):
    pass


def missing_driver(package: str, extra: str) -> ConnectorError:
    return ConnectorError(
        f"Python driver '{package}' is not installed. Run: pip install \"db-migration-validator[{extra}]\""
    )


def definition_hash(text: str | None) -> str | None:
    if not text:
        return None
    norm = " ".join(text.split()).lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


class Connector(ABC):
    engine: str = ""
    quote_open = '"'
    quote_close = '"'
    #: engines without enforced constraints / indexes (data warehouses)
    warehouse = False

    def __init__(self, conn: Connection):
        self.conn = conn
        self._db: Any = None

    # ------------------------------------------------------------------ lifecycle
    @abstractmethod
    def _connect(self) -> Any: ...

    def open(self) -> Connector:
        if self._db is None:
            self._db = self._connect()
        return self

    def close(self) -> None:
        if self._db is not None:
            try:
                self._db.close()
            finally:
                self._db = None

    def __enter__(self) -> Connector:
        return self.open()

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ querying
    def query(self, sql: str, params: Sequence[Any] | None = None) -> list[Row]:
        self.open()
        cur = self._db.cursor()
        try:
            if params:
                cur.execute(sql, list(params))
            else:
                cur.execute(sql)  # no params: drivers skip placeholder parsing, so '%' is literal
            if cur.description is None:
                return []
            names = [d[0].lower() for d in cur.description]
            return [dict(zip(names, r, strict=False)) for r in cur.fetchall()]
        finally:
            cur.close()

    def scalar(self, sql: str, params: Sequence[Any] | None = None) -> Any:
        rows = self.query(sql, params)
        return next(iter(rows[0].values())) if rows else None

    @abstractmethod
    def server_version(self) -> str: ...

    def test(self) -> str:
        """Open the connection and return the server version (used by `migval test-connection`)."""
        return self.server_version()

    # ------------------------------------------------------------------ catalog rows
    # Every method returns rows with lower-case keys documented below.
    @abstractmethod
    def _tables(self) -> list[Row]:
        """schema, name, row_estimate, partitioned"""

    @abstractmethod
    def _columns(self) -> list[Row]:
        """schema, table, name, ordinal, data_type, nullable, length, precision, scale,
        default, is_identity, is_computed, collation"""

    def _indexes(self) -> list[Row]:
        """schema, table, index_name, column, position, is_unique, is_primary, is_clustered"""
        return []

    def _primary_keys(self) -> list[Row]:
        """schema, table, name, column, position (default: derived from primary indexes)"""
        return [
            {
                "schema": r["schema"],
                "table": r["table"],
                "name": r["index_name"],
                "column": r["column"],
                "position": r["position"],
            }
            for r in self._indexes()
            if r.get("is_primary")
        ]

    def _foreign_keys(self) -> list[Row]:
        """schema, table, name, column, position, ref_schema, ref_table, ref_column, on_delete, on_update"""
        return []

    def _checks(self) -> list[Row]:
        """schema, table, name, expression"""
        return []

    def _code_objects(self) -> list[Row]:
        """schema, name, kind, definition, parent"""
        return []

    # ------------------------------------------------------------------ snapshot assembly
    def _schema_filter(self, column: str, scope: Scope | None) -> str:
        """SQL fragment limiting a catalog query to the scoped schemas (literals escaped)."""
        if not scope or not scope.schemas:
            return ""
        vals = ", ".join("'" + s.upper().replace("'", "''") + "'" for s in scope.schemas)
        return f" AND UPPER({column}) IN ({vals})"

    def _in_scope(self, schema: str, table: str, scope: Scope | None) -> bool:
        if scope is None:
            return True
        if scope.schemas and schema.lower() not in {s.lower() for s in scope.schemas}:
            return False
        fqn = f"{schema}.{table}".lower()
        inc = [p.lower() for p in scope.include_tables] or ["*"]
        exc = [p.lower() for p in scope.exclude_tables]
        ok = any(fnmatch.fnmatch(fqn, p) or fnmatch.fnmatch(table.lower(), p) for p in inc)
        bad = any(fnmatch.fnmatch(fqn, p) or fnmatch.fnmatch(table.lower(), p) for p in exc)
        return ok and not bad

    def snapshot(self, scope: Scope | None = None) -> Snapshot:
        self.scope = scope
        tables: dict[tuple[str, str], Table] = {}
        for r in self._tables():
            schema, name = str(r["schema"]), str(r["name"])
            if not self._in_scope(schema, name, scope):
                continue
            est = r.get("row_estimate")
            tables[(schema, name)] = Table(
                schema=schema,
                name=name,
                row_count_estimate=int(est) if est is not None and int(est) >= 0 else None,
                partitioned=bool(r.get("partitioned")),
            )

        def tbl(r: Row) -> Table | None:
            return tables.get((str(r["schema"]), str(r["table"])))

        for r in sorted(self._columns(), key=lambda x: (x["schema"], x["table"], int(x.get("ordinal") or 0))):
            t = tbl(r)
            if t is None:
                continue
            t.columns.append(
                Column(
                    name=str(r["name"]),
                    data_type=str(r["data_type"]).strip(),
                    ordinal=int(r.get("ordinal") or 0),
                    nullable=bool(r.get("nullable")),
                    length=_int(r.get("length")),
                    precision=_int(r.get("precision")),
                    scale=_int(r.get("scale")),
                    default=_strip_default(r.get("default")),
                    is_identity=bool(r.get("is_identity")),
                    is_computed=bool(r.get("is_computed")),
                    collation=r.get("collation"),
                    encrypted=bool(r.get("encrypted")),
                )
            )

        for key, rows in _group(self._primary_keys(), ("schema", "table", "name")).items():
            t = tables.get((key[0], key[1]))
            if t is not None:
                t.primary_key = [
                    str(x["column"]) for x in sorted(rows, key=lambda x: int(x["position"] or 0))
                ]
                t.primary_key_name = str(key[2])

        for key, rows in _group(self._indexes(), ("schema", "table", "index_name")).items():
            t = tables.get((key[0], key[1]))
            if t is None:
                continue
            rows = sorted(rows, key=lambda x: int(x["position"] or 0))
            t.indexes.append(
                Index(
                    name=str(key[2]),
                    columns=[str(x["column"] or "<expr>") for x in rows],
                    unique=bool(rows[0].get("is_unique")),
                    primary=bool(rows[0].get("is_primary")),
                    clustered=bool(rows[0].get("is_clustered")),
                )
            )

        for key, rows in _group(self._foreign_keys(), ("schema", "table", "name")).items():
            t = tables.get((key[0], key[1]))
            if t is None:
                continue
            rows = sorted(rows, key=lambda x: int(x["position"] or 0))
            t.foreign_keys.append(
                ForeignKey(
                    name=str(key[2]),
                    columns=[str(x["column"]) for x in rows],
                    ref_schema=str(rows[0]["ref_schema"]),
                    ref_table=str(rows[0]["ref_table"]),
                    ref_columns=[str(x["ref_column"]) for x in rows],
                    on_delete=_rule(rows[0].get("on_delete")),
                    on_update=_rule(rows[0].get("on_update")),
                )
            )

        for r in self._checks():
            t = tbl(r)
            if t is not None and r.get("expression"):
                t.checks.append(CheckConstraint(name=str(r["name"]), expression=str(r["expression"])))

        objects = []
        for r in self._code_objects():
            schema = str(r["schema"])
            if scope and scope.schemas and schema.lower() not in {s.lower() for s in scope.schemas}:
                continue
            objects.append(
                CodeObject(
                    schema=schema,
                    name=str(r["name"]),
                    kind=str(r["kind"]),
                    definition_hash=definition_hash(r.get("definition")),
                    parent=r.get("parent"),
                )
            )

        return Snapshot(
            engine=self.engine,
            database=self.conn.dataset or self.conn.database or self.conn.service_name or self.conn.sid or "",
            server_version=self.server_version(),
            platform=self.conn.platform,
            service=self.conn.service,
            captured_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            region=detect_region(self.conn),
            tables=sorted(tables.values(), key=lambda t: (t.schema.lower(), t.name.lower())),
            code_objects=sorted(objects, key=lambda o: (o.kind, o.schema.lower(), o.name.lower())),
        )

    # ------------------------------------------------------------------ data access
    def ident(self, name: str) -> str:
        return f"{self.quote_open}{name.replace(self.quote_close, self.quote_close * 2)}{self.quote_close}"

    def table_ref(self, schema: str, table: str) -> str:
        return f"{self.ident(schema)}.{self.ident(table)}"

    def placeholder(self, i: int) -> str:  # noqa: ARG002 - i used by numbered styles
        return "%s"

    def limit(self, sql: str, n: int) -> str:
        return f"{sql} LIMIT {int(n)}"

    def row_count(self, schema: str, table: str) -> int:
        return int(self.scalar(f"SELECT COUNT(*) AS n FROM {self.table_ref(schema, table)}"))

    def length_fn(self, expr: str) -> str:
        return f"LENGTH({expr})"

    def sum_expr(self, expr: str) -> str:
        return f"SUM(CAST({expr} AS DECIMAL(38,6)))"

    def column_profile(
        self, schema: str, table: str, columns: Iterable[tuple[str, Canon]]
    ) -> dict[str, dict[str, Any]]:
        """Null count plus min/max/sum (numbers), min/max (dates) and min/max length (strings)."""
        exprs: list[str] = ["COUNT(*) AS c__rows"]
        plan: list[tuple[str, str, str]] = []  # (column, metric, alias)
        for i, (col, canon) in enumerate(columns):
            q = self.ident(col)
            exprs.append(f"COUNT({q}) AS c{i}_nn")
            plan.append((col, "non_null", f"c{i}_nn"))
            fam = canon.family
            if fam in ("int", "decimal", "float"):
                exprs += [f"MIN({q}) AS c{i}_mn", f"MAX({q}) AS c{i}_mx", f"{self.sum_expr(q)} AS c{i}_sm"]
                plan += [(col, "min", f"c{i}_mn"), (col, "max", f"c{i}_mx"), (col, "sum", f"c{i}_sm")]
            elif fam in ("date", "timestamp"):
                exprs += [f"MIN({q}) AS c{i}_mn", f"MAX({q}) AS c{i}_mx"]
                plan += [(col, "min", f"c{i}_mn"), (col, "max", f"c{i}_mx")]
            elif fam == "string" and canon.length is not None:
                exprs += [f"MIN({self.length_fn(q)}) AS c{i}_ln", f"MAX({self.length_fn(q)}) AS c{i}_lx"]
                plan += [(col, "min_len", f"c{i}_ln"), (col, "max_len", f"c{i}_lx")]
        row = self.query(f"SELECT {', '.join(exprs)} FROM {self.table_ref(schema, table)}")[0]
        out: dict[str, dict[str, Any]] = {}
        total = row.get("c__rows")
        for col, metric, alias in plan:
            out.setdefault(col, {"rows": total})[metric] = row.get(alias)
        for stats in out.values():
            if stats.get("non_null") is not None and total is not None:
                stats["nulls"] = int(total) - int(stats.pop("non_null"))
        return out

    def first_keys(self, schema: str, table: str, key_cols: list[str], n: int) -> list[tuple[Any, ...]]:
        cols = ", ".join(self.ident(c) for c in key_cols)
        sql = self.limit(f"SELECT {cols} FROM {self.table_ref(schema, table)} ORDER BY {cols}", n)
        return [tuple(r.values()) for r in self.query(sql)]

    def fetch_by_keys(
        self,
        schema: str,
        table: str,
        key_cols: list[str],
        columns: list[str],
        keys: list[tuple[Any, ...]],
        chunk: int = 200,
    ) -> dict[tuple[Any, ...], dict[str, Any]]:
        """Fetch rows whose primary key is in ``keys``; returns {normalised key: row}."""
        from ..compare.values import norm_key  # local import avoids a cycle

        out: dict[tuple[Any, ...], dict[str, Any]] = {}
        columns = list(dict.fromkeys([*key_cols, *columns]))
        sel = ", ".join(self.ident(c) for c in columns)
        for start in range(0, len(keys), chunk):
            part = keys[start : start + chunk]
            params: list[Any] = []
            clauses = []
            for k in part:
                conds = []
                for col, val in zip(key_cols, k, strict=False):
                    conds.append(f"{self.ident(col)} = {self.placeholder(len(params))}")
                    params.append(val)
                clauses.append("(" + " AND ".join(conds) + ")")
            sql = f"SELECT {sel} FROM {self.table_ref(schema, table)} WHERE " + " OR ".join(clauses)
            for r in self.query(sql, params):
                vals = list(r.values())
                row = dict(zip(columns, vals, strict=False))
                out[norm_key(tuple(row[c] for c in key_cols))] = row
        return out


# ---------------------------------------------------------------------- helpers
def _int(v: Any) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _strip_default(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


_RULES = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}


def _rule(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    s = _RULES.get(s, s)
    return s.replace("_", " ").upper() or None


def _group(rows: list[Row], keys: tuple[str, ...]) -> dict[tuple[str, ...], list[Row]]:
    out: dict[tuple[str, ...], list[Row]] = {}
    for r in rows:
        out.setdefault(tuple(str(r[k]) for k in keys), []).append(r)
    return out
