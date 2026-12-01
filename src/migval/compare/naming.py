"""Match source objects to target objects across naming conventions.

Handles the three things that change in almost every migration:
case (Oracle ``ORDERS`` vs Postgres ``orders``), style (SQL Server ``OrderDate``
vs ``order_date``) and schema (``dbo`` -> ``public``), plus explicit overrides.
"""

from __future__ import annotations

import re

from ..config import Mapping
from ..models import Column, Snapshot, Table

_CAMEL1 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL2 = re.compile(r"([a-z0-9])([A-Z])")


def to_snake(name: str) -> str:
    s = _CAMEL1.sub(r"\1_\2", name.strip())
    s = _CAMEL2.sub(r"\1_\2", s)
    return re.sub(r"[\s\-]+", "_", s).lower()


class NameMatcher:
    def __init__(self, mapping: Mapping):
        self.m = mapping
        self.schema_map = {self.key(k): v for k, v in mapping.schemas.items()}
        self.table_map = {self._fqn_key(k): v for k, v in mapping.tables.items()}
        self.column_map = {self._fqn_key(k): v for k, v in mapping.columns.items()}
        self.auto_schema: tuple[str, str] | None = None

    def key(self, name: str) -> str:
        if self.m.snake_case:
            return to_snake(name)
        return name.lower() if self.m.case_insensitive else name

    def _fqn_key(self, fqn: str) -> str:
        return ".".join(self.key(p) for p in fqn.split("."))

    def target_schema(self, schema: str) -> str:
        k = self.key(schema)
        if k in self.schema_map:
            return self.schema_map[k]
        if self.auto_schema and k == self.key(self.auto_schema[0]):
            return self.auto_schema[1]
        return schema

    def table_key(self, schema: str, name: str) -> tuple[str, str]:
        return self.key(schema), self.key(name)

    def target_key_for(self, t: Table) -> tuple[str, str]:
        explicit = self.table_map.get(self._fqn_key(t.fqn))
        if explicit:
            parts = explicit.split(".")
            if len(parts) == 1:
                return self.table_key(self.target_schema(t.schema), parts[0])
            return self.table_key(parts[0], parts[1])
        return self.table_key(self.target_schema(t.schema), t.name)

    def ref_key(self, schema: str, table: str) -> tuple[str, str]:
        """Target-side key of a source FK reference."""
        return self.target_key_for(Table(schema=schema, name=table))

    def column_key(self, t: Table, c: Column) -> str:
        explicit = self.column_map.get(self._fqn_key(f"{t.fqn}.{c.name}"))
        return self.key(explicit) if explicit else self.key(c.name)

    def maybe_auto_map_schema(self, src: Snapshot, tgt: Snapshot) -> str | None:
        """If both sides have exactly one schema and no mapping was given, pair them up."""
        if self.schema_map:
            return None
        s = {t.schema for t in src.tables}
        g = {t.schema for t in tgt.tables}
        if len(s) == 1 and len(g) == 1:
            a, b = next(iter(s)), next(iter(g))
            if self.key(a) != self.key(b):
                self.auto_schema = (a, b)
                return f"{a} -> {b}"
        return None

    def pair_tables(
        self, src: Snapshot, tgt: Snapshot
    ) -> tuple[list[tuple[Table, Table]], list[Table], list[Table]]:
        by_key = {self.table_key(t.schema, t.name): t for t in tgt.tables}
        matched, missing = [], []
        used: set[tuple[str, str]] = set()
        for s in src.tables:
            k = self.target_key_for(s)
            t = by_key.get(k)
            if t is None:
                missing.append(s)
            else:
                matched.append((s, t))
                used.add(k)
        extra = [t for k, t in by_key.items() if k not in used]
        return matched, missing, extra

    def pair_columns(
        self, s: Table, t: Table
    ) -> tuple[list[tuple[Column, Column]], list[Column], list[Column]]:
        by_key = {self.key(c.name): c for c in t.columns}
        matched, missing, used = [], [], set()
        for c in s.columns:
            k = self.column_key(s, c)
            tc = by_key.get(k)
            if tc is None:
                missing.append(c)
            else:
                matched.append((c, tc))
                used.add(k)
        extra = [c for k, c in by_key.items() if k not in used]
        return matched, missing, extra
