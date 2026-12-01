"""MySQL family: Amazon RDS / Aurora MySQL, RDS for MariaDB, Cloud SQL for MySQL,
Azure Database for MySQL Flexible Server. In MySQL a *schema* is a database."""

from __future__ import annotations

from typing import Any

from .auth import resolve_password
from .base import Connector, ConnectorError, Row, missing_driver

SYSTEM = "('mysql','information_schema','performance_schema','sys')"


class MySqlConnector(Connector):
    engine = "mysql"
    quote_open = quote_close = "`"

    def _connect(self) -> Any:
        try:
            import pymysql
        except ImportError as e:
            raise missing_driver("pymysql", "mysql") from e
        c = self.conn
        opts = dict(c.options)
        if c.platform != "on-prem" or c.auth != "password":
            opts.setdefault("ssl", {"check_hostname": True} if opts.pop("ssl_verify", True) else {})
        try:
            return pymysql.connect(
                host=c.host,
                port=c.port,
                user=c.username,
                password=resolve_password(c) or "",
                database=c.database,
                connect_timeout=30,
                autocommit=True,
                charset="utf8mb4",
                **opts,
            )
        except pymysql.MySQLError as e:  # pragma: no cover - needs a server
            raise ConnectorError(f"MySQL connection failed: {e}") from e

    def server_version(self) -> str:
        return "MySQL " + str(self.scalar("SELECT VERSION() AS v"))

    def length_fn(self, expr: str) -> str:
        return f"CHAR_LENGTH({expr})"

    def sum_expr(self, expr: str) -> str:
        return f"SUM({expr})"

    def _f(self, col: str) -> str:
        return f"{col} NOT IN {SYSTEM}" + self._schema_filter(col, getattr(self, "scope", None))

    def _tables(self) -> list[Row]:
        return self.query(f"""
            SELECT TABLE_SCHEMA AS `schema`, TABLE_NAME AS name, TABLE_ROWS AS row_estimate,
                   (CREATE_OPTIONS LIKE '%%partitioned%%') AS partitioned
            FROM information_schema.TABLES WHERE TABLE_TYPE = 'BASE TABLE' AND {self._f("TABLE_SCHEMA")}""")

    def _columns(self) -> list[Row]:
        rows = self.query(f"""
            SELECT TABLE_SCHEMA AS `schema`, TABLE_NAME AS `table`, COLUMN_NAME AS name,
                   ORDINAL_POSITION AS ordinal, DATA_TYPE AS data_type, COLUMN_TYPE AS column_type,
                   (IS_NULLABLE = 'YES') AS nullable, CHARACTER_MAXIMUM_LENGTH AS length,
                   NUMERIC_PRECISION AS `precision`, NUMERIC_SCALE AS nscale, DATETIME_PRECISION AS dscale,
                   COLUMN_DEFAULT AS `default`, (EXTRA LIKE '%%auto_increment%%') AS is_identity,
                   (EXTRA LIKE '%%GENERATED%%') AS is_computed, COLLATION_NAME AS collation
            FROM information_schema.COLUMNS WHERE {self._f("TABLE_SCHEMA")}""")
        for r in rows:
            t = str(r["data_type"]).lower()
            if "unsigned" in str(r.pop("column_type", "")).lower():
                r["data_type"] = f"{t} unsigned"
            if t in ("decimal", "numeric"):
                r["scale"] = r.get("nscale")
            elif t in ("datetime", "timestamp", "time"):
                r["scale"], r["precision"] = r.get("dscale"), None
            elif t != "bit":
                r["precision"], r["scale"] = None, None
            if t not in ("char", "varchar", "binary", "varbinary", "enum", "set"):
                r["length"] = None
            r.pop("nscale", None)
            r.pop("dscale", None)
        return rows

    def _indexes(self) -> list[Row]:
        return self.query(f"""
            SELECT TABLE_SCHEMA AS `schema`, TABLE_NAME AS `table`, INDEX_NAME AS index_name,
                   COLUMN_NAME AS `column`, SEQ_IN_INDEX AS position, (NON_UNIQUE = 0) AS is_unique,
                   (INDEX_NAME = 'PRIMARY') AS is_primary, (INDEX_NAME = 'PRIMARY') AS is_clustered
            FROM information_schema.STATISTICS WHERE {self._f("TABLE_SCHEMA")}""")

    def _foreign_keys(self) -> list[Row]:
        return self.query(f"""
            SELECT k.TABLE_SCHEMA AS `schema`, k.TABLE_NAME AS `table`, k.CONSTRAINT_NAME AS name,
                   k.COLUMN_NAME AS `column`, k.ORDINAL_POSITION AS position,
                   k.REFERENCED_TABLE_SCHEMA AS ref_schema, k.REFERENCED_TABLE_NAME AS ref_table,
                   k.REFERENCED_COLUMN_NAME AS ref_column, r.DELETE_RULE AS on_delete, r.UPDATE_RULE AS on_update
            FROM information_schema.KEY_COLUMN_USAGE k
            JOIN information_schema.REFERENTIAL_CONSTRAINTS r
              ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME
            WHERE k.REFERENCED_TABLE_NAME IS NOT NULL AND {self._f("k.TABLE_SCHEMA")}""")

    def _checks(self) -> list[Row]:
        try:
            return self.query(f"""
                SELECT t.TABLE_SCHEMA AS `schema`, t.TABLE_NAME AS `table`, c.CONSTRAINT_NAME AS name,
                       c.CHECK_CLAUSE AS expression
                FROM information_schema.CHECK_CONSTRAINTS c
                JOIN information_schema.TABLE_CONSTRAINTS t
                  ON t.CONSTRAINT_SCHEMA = c.CONSTRAINT_SCHEMA AND t.CONSTRAINT_NAME = c.CONSTRAINT_NAME
                WHERE {self._f("t.TABLE_SCHEMA")}""")
        except Exception:  # MySQL < 8.0.16 has no CHECK_CONSTRAINTS
            return []

    def _code_objects(self) -> list[Row]:
        return self.query(f"""
            SELECT TABLE_SCHEMA AS `schema`, TABLE_NAME AS name, 'view' AS kind, VIEW_DEFINITION AS definition,
                   NULL AS parent FROM information_schema.VIEWS WHERE {self._f("TABLE_SCHEMA")}
            UNION ALL
            SELECT ROUTINE_SCHEMA, ROUTINE_NAME, LOWER(ROUTINE_TYPE), ROUTINE_DEFINITION, NULL
            FROM information_schema.ROUTINES WHERE {self._f("ROUTINE_SCHEMA")}
            UNION ALL
            SELECT TRIGGER_SCHEMA, TRIGGER_NAME, 'trigger', ACTION_STATEMENT, EVENT_OBJECT_TABLE
            FROM information_schema.TRIGGERS WHERE {self._f("TRIGGER_SCHEMA")}""")
