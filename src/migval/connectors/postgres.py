"""PostgreSQL family: Amazon RDS / Aurora PostgreSQL, Cloud SQL for PostgreSQL, AlloyDB,
Azure Database for PostgreSQL Flexible Server. Amazon Redshift subclasses this."""

from __future__ import annotations

from typing import Any

from .auth import resolve_password
from .base import Connector, ConnectorError, Row, missing_driver

SYSTEM = "('pg_catalog','information_schema','pg_toast','pg_internal','catalog_history')"
_SYS_PREFIX = "{col} NOT LIKE 'pg\\_temp%' AND {col} NOT LIKE 'pg\\_toast%'"


class PostgresConnector(Connector):
    engine = "postgres"

    def _connect(self) -> Any:
        try:
            import psycopg
        except ImportError as e:
            raise missing_driver("psycopg", "postgres") from e
        c = self.conn
        opts = dict(c.options)
        opts.setdefault("sslmode", "require" if c.platform != "on-prem" else "prefer")
        opts.setdefault("connect_timeout", 30)
        opts.setdefault("application_name", "migval")
        try:
            return psycopg.connect(
                host=c.host,
                port=c.port,
                dbname=c.database,
                user=c.username,
                password=resolve_password(c),
                autocommit=True,
                **opts,
            )
        except psycopg.Error as e:  # pragma: no cover - needs a server
            raise ConnectorError(f"PostgreSQL connection failed: {e}") from e

    def server_version(self) -> str:
        return str(self.scalar("SELECT version() AS v") or "").split(",")[0]

    def sum_expr(self, expr: str) -> str:
        return f"SUM({expr}::numeric)"

    def _f(self, col: str) -> str:
        return (
            f"{col} NOT IN {SYSTEM} AND "
            + _SYS_PREFIX.format(col=col)
            + self._schema_filter(col, getattr(self, "scope", None))
        )

    # ------------------------------------------------------------------ catalog
    def _tables(self) -> list[Row]:
        return self.query(f"""
            SELECT n.nspname AS schema, c.relname AS name, c.reltuples::bigint AS row_estimate,
                   (c.relkind = 'p') AS partitioned
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND {self._f("n.nspname")}""")

    def _columns(self) -> list[Row]:
        rows = self.query(f"""
            SELECT table_schema AS schema, table_name AS "table", column_name AS name,
                   ordinal_position AS ordinal,
                   CASE WHEN data_type IN ('USER-DEFINED', 'ARRAY') THEN udt_name ELSE data_type END AS data_type,
                   (is_nullable = 'YES') AS nullable, character_maximum_length AS length,
                   numeric_precision AS precision, numeric_scale AS nscale, datetime_precision AS dscale,
                   column_default AS "default", (is_identity = 'YES') AS is_identity,
                   (is_generated = 'ALWAYS') AS is_computed, collation_name AS collation
            FROM information_schema.columns WHERE {self._f("table_schema")}""")
        return [_pg_sizes(r) for r in rows]

    def _indexes(self) -> list[Row]:
        return self.query(f"""
            SELECT n.nspname AS schema, t.relname AS "table", i.relname AS index_name,
                   a.attname AS "column", k.ord AS position, ix.indisunique AS is_unique,
                   ix.indisprimary AS is_primary, ix.indisclustered AS is_clustered
            FROM pg_index ix
            JOIN pg_class t ON t.oid = ix.indrelid
            JOIN pg_class i ON i.oid = ix.indexrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            CROSS JOIN LATERAL unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ord)
            LEFT JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
            WHERE k.ord <= ix.indnkeyatts AND {self._f("n.nspname")}""")

    def _foreign_keys(self) -> list[Row]:
        return self.query(f"""
            SELECT n.nspname AS schema, t.relname AS "table", con.conname AS name, a.attname AS "column",
                   k.ord AS position, rn.nspname AS ref_schema, rt.relname AS ref_table,
                   ra.attname AS ref_column, con.confdeltype AS on_delete, con.confupdtype AS on_update
            FROM pg_constraint con
            JOIN pg_class t ON t.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_class rt ON rt.oid = con.confrelid
            JOIN pg_namespace rn ON rn.oid = rt.relnamespace
            CROSS JOIN LATERAL unnest(con.conkey, con.confkey) WITH ORDINALITY AS k(attnum, rattnum, ord)
            JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
            JOIN pg_attribute ra ON ra.attrelid = con.confrelid AND ra.attnum = k.rattnum
            WHERE con.contype = 'f' AND {self._f("n.nspname")}""")

    def _checks(self) -> list[Row]:
        return self.query(f"""
            SELECT n.nspname AS schema, t.relname AS "table", con.conname AS name,
                   pg_get_constraintdef(con.oid) AS expression
            FROM pg_constraint con
            JOIN pg_class t ON t.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE con.contype = 'c' AND {self._f("n.nspname")}""")

    def _code_objects(self) -> list[Row]:
        f = self._f("n.nspname")
        return self.query(f"""
            SELECT n.nspname AS schema, c.relname AS name, 'view' AS kind,
                   pg_get_viewdef(c.oid) AS definition, NULL AS parent
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('v', 'm') AND {f}
            UNION ALL
            SELECT n.nspname, p.proname, CASE p.prokind WHEN 'p' THEN 'procedure' ELSE 'function' END,
                   p.prosrc, NULL
            FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE p.prokind IN ('f', 'p') AND {f}
              AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
              AND p.prorettype <> 'trigger'::regtype
            UNION ALL
            SELECT n.nspname, tg.tgname, 'trigger', NULL, c.relname
            FROM pg_trigger tg JOIN pg_class c ON c.oid = tg.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE NOT tg.tgisinternal AND {f}
            UNION ALL
            SELECT n.nspname, c.relname, 'sequence', NULL, NULL
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'S' AND {f}
              AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype IN ('a', 'i'))""")


def _pg_sizes(r: Row) -> Row:
    t = str(r["data_type"]).lower()
    if t in ("numeric", "decimal"):
        r["scale"] = r.get("nscale")
    elif t.startswith(("time", "interval")):
        r["scale"] = r.get("dscale")
        r["precision"] = None
    else:
        r["precision"] = None if t not in ("float", "double precision", "real") else r.get("precision")
        r["scale"] = None
    r.pop("nscale", None)
    r.pop("dscale", None)
    return r


class RedshiftConnector(PostgresConnector):
    """Amazon Redshift (provisioned or Serverless). No indexes; PK/FK are informational only."""

    engine = "redshift"
    warehouse = True

    def _tables(self) -> list[Row]:
        return self.query(f"""
            SELECT "schema" AS schema, "table" AS name, tbl_rows AS row_estimate, false AS partitioned
            FROM svv_table_info WHERE {self._f('"schema"')}
            UNION
            SELECT table_schema, table_name, NULL, false FROM information_schema.tables
            WHERE table_type = 'BASE TABLE' AND {self._f("table_schema")}""")

    def _columns(self) -> list[Row]:
        rows = self.query(f"""
            SELECT table_schema AS schema, table_name AS "table", column_name AS name,
                   ordinal_position AS ordinal, data_type AS data_type, (is_nullable = 'YES') AS nullable,
                   character_maximum_length AS length, numeric_precision AS precision, numeric_scale AS nscale,
                   NULL::int AS dscale, column_default AS "default",
                   (column_default LIKE '%identity%') AS is_identity, false AS is_computed, NULL AS collation
            FROM svv_columns WHERE {self._f("table_schema")}""")
        return [_pg_sizes(r) for r in rows]

    def _indexes(self) -> list[Row]:
        return []

    def _primary_keys(self) -> list[Row]:
        return self.query(f"""
            SELECT tc.table_schema AS schema, tc.table_name AS "table", tc.constraint_name AS name,
                   kcu.column_name AS "column", kcu.ordinal_position AS position
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON kcu.constraint_name = tc.constraint_name AND kcu.table_schema = tc.table_schema
             AND kcu.table_name = tc.table_name
            WHERE tc.constraint_type = 'PRIMARY KEY' AND {self._f("tc.table_schema")}""")

    def _foreign_keys(self) -> list[Row]:
        return []

    def _checks(self) -> list[Row]:
        return []

    def _code_objects(self) -> list[Row]:
        return self.query(f"""
            SELECT table_schema AS schema, table_name AS name, 'view' AS kind, view_definition AS definition,
                   NULL AS parent
            FROM information_schema.views WHERE {self._f("table_schema")}""")


__all__ = ["PostgresConnector", "RedshiftConnector", "ConnectorError"]
