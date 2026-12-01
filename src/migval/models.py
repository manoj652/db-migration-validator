"""Engine-neutral schema snapshot model.

Every connector produces a :class:`Snapshot`. The comparators only ever see
snapshots, so schema comparison can run offline from two JSON files and is
fully unit-testable without a database.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Column:
    name: str
    data_type: str  # raw, engine-specific type name, e.g. "nvarchar", "NUMBER"
    ordinal: int = 0
    nullable: bool = True
    length: int | None = None  # characters for strings, bytes for binary; -1 = MAX
    precision: int | None = None
    scale: int | None = None
    default: str | None = None
    is_identity: bool = False
    is_computed: bool = False
    collation: str | None = None
    encrypted: bool = False  # column-level encryption (SQL Server Always Encrypted, Oracle TDE column)


@dataclass
class Index:
    name: str
    columns: list[str]
    unique: bool = False
    primary: bool = False
    clustered: bool = False


@dataclass
class ForeignKey:
    name: str
    columns: list[str]
    ref_schema: str
    ref_table: str
    ref_columns: list[str]
    on_delete: str | None = None
    on_update: str | None = None


@dataclass
class CheckConstraint:
    name: str
    expression: str


@dataclass
class Table:
    schema: str
    name: str
    columns: list[Column] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    primary_key_name: str | None = None
    indexes: list[Index] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    checks: list[CheckConstraint] = field(default_factory=list)
    row_count_estimate: int | None = None
    partitioned: bool = False

    @property
    def fqn(self) -> str:
        return f"{self.schema}.{self.name}"

    def column(self, name: str) -> Column | None:
        key = name.lower()
        return next((c for c in self.columns if c.name.lower() == key), None)


@dataclass
class CodeObject:
    """A view, procedure, function, trigger, sequence or synonym."""

    schema: str
    name: str
    kind: str  # view | procedure | function | trigger | sequence | synonym | package
    definition_hash: str | None = None
    parent: str | None = None  # owning table for triggers

    @property
    def fqn(self) -> str:
        return f"{self.schema}.{self.name}"


@dataclass
class Snapshot:
    engine: str  # sqlserver | oracle | postgres | mysql | redshift | bigquery
    database: str
    server_version: str | None = None
    platform: str | None = None  # on-prem | aws | gcp | azure
    service: str | None = None  # e.g. aurora-postgresql, azure-sql-database
    captured_at: str | None = None
    region: str | None = None  # cloud region / location, for data-residency checks
    tables: list[Table] = field(default_factory=list)
    code_objects: list[CodeObject] = field(default_factory=list)

    # ---- (de)serialisation -------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, default=str), encoding="utf-8")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Snapshot:
        tables = []
        for t in d.get("tables", []):
            tables.append(
                Table(
                    schema=t["schema"],
                    name=t["name"],
                    columns=[Column(**c) for c in t.get("columns", [])],
                    primary_key=list(t.get("primary_key", [])),
                    primary_key_name=t.get("primary_key_name"),
                    indexes=[Index(**i) for i in t.get("indexes", [])],
                    foreign_keys=[ForeignKey(**f) for f in t.get("foreign_keys", [])],
                    checks=[CheckConstraint(**c) for c in t.get("checks", [])],
                    row_count_estimate=t.get("row_count_estimate"),
                    partitioned=t.get("partitioned", False),
                )
            )
        return cls(
            engine=d["engine"],
            database=d.get("database", ""),
            server_version=d.get("server_version"),
            platform=d.get("platform"),
            service=d.get("service"),
            captured_at=d.get("captured_at"),
            region=d.get("region"),
            tables=tables,
            code_objects=[CodeObject(**o) for o in d.get("code_objects", [])],
        )

    @classmethod
    def load(cls, path: str | Path) -> Snapshot:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def objects_of(self, kind: str) -> list[CodeObject]:
        return [o for o in self.code_objects if o.kind == kind]
