"""Validation config: connection details, scope, name mapping, checks, reporting.

Secrets are never stored in the YAML: any ``${VAR}`` or ``${VAR:-default}`` is
resolved from the environment when the file is loaded.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

Engine = Literal["sqlserver", "oracle", "postgres", "mysql", "redshift", "bigquery"]

# Cloud service -> wire engine. One connector serves every managed flavour of an engine.
SERVICES: dict[str, dict[str, Engine]] = {
    "on-prem": {
        "sqlserver": "sqlserver",
        "oracle": "oracle",
        "postgresql": "postgres",
        "mysql": "mysql",
    },
    "aws": {
        "rds-sqlserver": "sqlserver",
        "rds-oracle": "oracle",
        "rds-postgresql": "postgres",
        "aurora-postgresql": "postgres",
        "rds-mysql": "mysql",
        "rds-mariadb": "mysql",
        "aurora-mysql": "mysql",
        "redshift": "redshift",
        "redshift-serverless": "redshift",
    },
    "gcp": {
        "cloudsql-sqlserver": "sqlserver",
        "cloudsql-postgresql": "postgres",
        "alloydb": "postgres",
        "cloudsql-mysql": "mysql",
        "bigquery": "bigquery",
    },
    "azure": {
        "azure-sql-database": "sqlserver",
        "azure-sql-managed-instance": "sqlserver",
        "sqlserver-on-azure-vm": "sqlserver",
        "synapse-dedicated-pool": "sqlserver",
        "azure-postgresql-flexible": "postgres",
        "azure-mysql-flexible": "mysql",
        "oracle-database-at-azure": "oracle",
    },
}

DEFAULT_PORTS: dict[str, int] = {
    "sqlserver": 1433,
    "oracle": 1521,
    "postgres": 5432,
    "mysql": 3306,
    "redshift": 5439,
}

_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _expand(value: Any) -> Any:
    if isinstance(value, str):

        def repl(m: re.Match[str]) -> str:
            name, default = m.group(1), m.group(2)
            if name in os.environ:
                return os.environ[name]
            if default is not None:
                return default
            raise ValueError(f"Environment variable ${{{name}}} is not set (referenced in config)")

        return _ENV.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


class Connection(BaseModel):
    """Connection details for one side of the migration."""

    platform: Literal["on-prem", "aws", "gcp", "azure"] = "on-prem"
    service: str | None = None  # see SERVICES; inferred from engine when omitted
    engine: Engine | None = None
    host: str | None = None
    port: int | None = None
    database: str | None = None
    service_name: str | None = None  # Oracle service name (or use `database`)
    sid: str | None = None  # Oracle SID
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    auth: Literal["password", "aws_iam", "azure_ad", "gcp_adc", "windows"] = "password"
    region: str | None = None  # for aws_iam token generation
    project: str | None = None  # GCP project for BigQuery
    dataset: str | None = None  # BigQuery dataset (acts as schema)
    location: str | None = None  # BigQuery location
    options: dict[str, Any] = Field(default_factory=dict)  # driver-specific extras
    label: str | None = None

    @model_validator(mode="after")
    def _resolve_engine(self) -> Connection:
        services = SERVICES[self.platform]
        if self.service:
            if self.service not in services:
                allowed = ", ".join(sorted(services))
                raise ValueError(
                    f"Unknown service '{self.service}' for platform '{self.platform}'. Use one of: {allowed}"
                )
            implied = services[self.service]
            if self.engine and self.engine != implied:
                raise ValueError(f"service '{self.service}' runs engine '{implied}', not '{self.engine}'")
            self.engine = implied
        if not self.engine:
            raise ValueError("Set `engine` or `service` for every connection")
        if self.port is None and self.engine in DEFAULT_PORTS:
            self.port = DEFAULT_PORTS[self.engine]
        return self

    def display(self) -> str:
        if self.label:
            return self.label
        where = self.service or self.engine
        loc = self.project or self.host or "?"
        db = self.dataset or self.database or self.service_name or self.sid or ""
        return f"{self.platform}/{where} {loc}/{db}".strip()


class Scope(BaseModel):
    schemas: list[str] = Field(default_factory=list)  # empty = all user schemas
    include_tables: list[str] = Field(default_factory=lambda: ["*"])  # fnmatch on schema.table
    exclude_tables: list[str] = Field(default_factory=list)


class Mapping(BaseModel):
    """How source names map to target names."""

    schemas: dict[str, str] = Field(default_factory=dict)  # source schema -> target schema
    tables: dict[str, str] = Field(default_factory=dict)  # "schema.table" -> "schema.table"
    columns: dict[str, str] = Field(default_factory=dict)  # "schema.table.col" -> "col"
    case_insensitive: bool = True
    snake_case: bool = False  # match OrderDate <-> order_date (typical for SQL Server -> Postgres)


class Checks(BaseModel):
    schema_: bool = Field(default=True, alias="schema")
    types: bool = True
    nullability: bool = True
    defaults: bool = True
    constraints: bool = True
    indexes: bool = True
    code_objects: bool = True
    row_counts: bool = True
    row_count_tolerance_pct: float = 0.0
    column_profile: bool = False  # null counts, min/max/sum per column
    sample_rows: int = 0  # compare first N rows by primary key, value by value
    float_tolerance: float = 1e-6
    ignore_rules: list[str] = Field(default_factory=list)  # e.g. ["MV-IDX-MISSING"]
    ignore_objects: list[str] = Field(default_factory=list)  # fnmatch on finding.object
    parallelism: int = 4

    model_config = {"populate_by_name": True}


class Report(BaseModel):
    formats: list[Literal["html", "json", "md", "junit"]] = Field(default_factory=lambda: ["html", "json"])
    output_dir: str = "reports"
    fail_on: Literal["error", "warning", "never"] = "error"

    @field_validator("formats", mode="before")
    @classmethod
    def _split(cls, v: Any) -> Any:
        return [s.strip() for s in v.split(",")] if isinstance(v, str) else v


class Reconciliation(BaseModel):
    """A control total: COUNT(*) and SUM(measures) per group, compared exactly on both sides."""

    name: str
    table: str  # source "schema.table"; the target table is resolved through `mapping`
    group_by: list[str] = Field(default_factory=list)  # source column names
    sum: list[str] = Field(default_factory=list)  # source column names (amounts, balances ...)
    where: str | None = None  # applied to both sides (write it in portable SQL)
    source_where: str | None = None  # side-specific filters override `where`
    target_where: str | None = None
    tolerance: str = "0"  # absolute, per group and measure; keep 0 for money

    @field_validator("tolerance", mode="before")
    @classmethod
    def _num(cls, v: Any) -> str:
        return str(v)


class SensitiveData(BaseModel):
    detect: bool = True  # classify card, account, national-id and personal columns by name
    mask: Literal["sensitive", "all", "none"] = "sensitive"  # what to mask in reports
    columns: dict[str, str] = Field(default_factory=dict)  # "schema.table.col": class (manual tagging)
    ignore: list[str] = Field(default_factory=list)  # fnmatch on schema.table.col


class Residency(BaseModel):
    allowed_regions: list[str] = Field(default_factory=list)  # e.g. [ap-south-1, asia-south1, centralindia]


class Evidence(BaseModel):
    enabled: bool = True
    signing_key_env: str = "MIGVAL_SIGNING_KEY"  # HMAC-SHA256 key for the manifest, if set
    record_operator: bool = True  # OS user and host name in the manifest
    approvers: list[str] = Field(
        default_factory=lambda: [
            "Migration lead",
            "Database administrator",
            "Application / business owner",
            "Risk & compliance",
        ]
    )


class Config(BaseModel):
    project: str = "Database migration validation"
    policy: Literal["standard", "banking"] = "standard"
    source: Connection
    target: Connection
    scope: Scope = Field(default_factory=Scope)
    mapping: Mapping = Field(default_factory=Mapping)
    checks: Checks = Field(default_factory=Checks)
    reconciliation: list[Reconciliation] = Field(default_factory=list)
    sensitive_data: SensitiveData = Field(default_factory=SensitiveData)
    residency: Residency = Field(default_factory=Residency)
    evidence: Evidence = Field(default_factory=Evidence)
    report: Report = Field(default_factory=Report)

    @model_validator(mode="after")
    def _banking_defaults(self) -> Config:
        """The banking policy turns on exact data checks unless the config says otherwise."""
        if self.policy == "banking":
            if "column_profile" not in self.checks.model_fields_set:
                self.checks.column_profile = True
            if "sample_rows" not in self.checks.model_fields_set:
                self.checks.sample_rows = 500
            self.checks.row_count_tolerance_pct = 0.0  # every row is accounted for
        return self

    def redacted(self) -> dict[str, Any]:
        """Config as a dict with every secret removed (for evidence manifests)."""
        d = self.model_dump(mode="json", by_alias=True)
        for side in ("source", "target"):
            conn = d.get(side, {})
            if conn.get("password"):
                conn["password"] = "***"
            for k in list(conn.get("options", {})):
                if any(s in k.lower() for s in ("pwd", "password", "secret", "token", "key")):
                    conn["options"][k] = "***"
        return d


def load_config(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return Config.model_validate(_expand(raw))
