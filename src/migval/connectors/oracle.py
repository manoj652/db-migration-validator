"""Oracle family: on-prem Oracle, Amazon RDS for Oracle, Oracle Database@Azure / @Google Cloud.

Uses python-oracledb in *thin* mode, so no Oracle Instant Client is needed.
Requires Oracle 12.2+ (``ALL_USERS.ORACLE_MAINTAINED``, identity columns, ``SEARCH_CONDITION_VC``).
"""

from __future__ import annotations

import re
from typing import Any

from .base import Connector, ConnectorError, Row, missing_driver

_USER_OWNED = "JOIN all_users u ON u.username = {col} AND u.oracle_maintained = 'N'"
_NOT_NULL_CHECK = re.compile(r'^\s*"?[\w$#]+"?\s+IS\s+NOT\s+NULL\s*$', re.IGNORECASE)


class OracleConnector(Connector):
    engine = "oracle"

    def _connect(self) -> Any:
        try:
            import oracledb
        except ImportError as e:
            raise missing_driver("oracledb", "oracle") from e
        oracledb.defaults.fetch_lobs = False  # CLOB/BLOB arrive as str/bytes, comparable with other drivers
        oracledb.defaults.fetch_decimals = True  # NUMBER -> Decimal: exact, never a lossy float
        c = self.conn
        dsn = c.options.get("dsn")
        if not dsn:
            if c.sid:
                dsn = oracledb.makedsn(c.host, c.port, sid=c.sid)
            else:
                dsn = oracledb.makedsn(c.host, c.port, service_name=c.service_name or c.database)
        kwargs: dict[str, Any] = {"user": c.username, "password": c.password, "dsn": dsn}
        for k in ("wallet_location", "wallet_password", "config_dir", "ssl_server_dn_match"):
            if k in c.options:
                kwargs[k] = c.options[k]
        try:
            return oracledb.connect(**kwargs)
        except oracledb.Error as e:  # pragma: no cover - needs a server
            raise ConnectorError(f"Oracle connection failed: {e}") from e

    def placeholder(self, i: int) -> str:
        return f":{i + 1}"

    def limit(self, sql: str, n: int) -> str:
        return f"{sql} FETCH FIRST {int(n)} ROWS ONLY"

    def sum_expr(self, expr: str) -> str:
        return f"SUM({expr})"

    def server_version(self) -> str:
        self.open()
        return f"Oracle {self._db.version}"

    def _scope_owner(self, col: str) -> str:
        return self._schema_filter(col, getattr(self, "scope", None))

    # ------------------------------------------------------------------ catalog
    def _tables(self) -> list[Row]:
        return self.query(f"""
            SELECT t.owner AS schema, t.table_name AS name, t.num_rows AS row_estimate,
                   CASE WHEN t.partitioned = 'YES' THEN 1 ELSE 0 END AS partitioned
            FROM all_tables t {_USER_OWNED.format(col="t.owner")}
            WHERE t.nested = 'NO' AND t.secondary = 'N' AND t.table_name NOT LIKE 'BIN$%'
              AND (t.iot_type IS NULL OR t.iot_type = 'IOT')
              AND t.temporary = 'N' {self._scope_owner("t.owner")}""")

    def _columns(self) -> list[Row]:
        rows = self.query(f"""
            SELECT c.owner AS schema, c.table_name AS "TABLE", c.column_name AS name, c.column_id AS ordinal,
                   c.data_type AS data_type, CASE WHEN c.nullable = 'Y' THEN 1 ELSE 0 END AS nullable,
                   CASE WHEN c.data_type IN ('CHAR','VARCHAR2','NCHAR','NVARCHAR2','VARCHAR') THEN c.char_length
                        WHEN c.data_type = 'RAW' THEN c.data_length END AS length,
                   c.data_precision AS precision, c.data_scale AS scale, c.data_default AS "DEFAULT",
                   CASE WHEN c.identity_column = 'YES' THEN 1 ELSE 0 END AS is_identity,
                   CASE WHEN c.virtual_column = 'YES' THEN 1 ELSE 0 END AS is_computed
            FROM all_tab_cols c
            JOIN all_tables t ON t.owner = c.owner AND t.table_name = c.table_name
            {_USER_OWNED.format(col="c.owner")}
            WHERE c.hidden_column = 'NO' {self._scope_owner("c.owner")}""")
        for r in rows:
            # TIMESTAMP(6) WITH TIME ZONE -> TIMESTAMP WITH TIME ZONE; precision lives in data_scale
            r["data_type"] = re.sub(r"\(\d+\)", "", str(r["data_type"]))
        try:  # TDE column encryption; the view needs SELECT_CATALOG_ROLE
            enc = {
                (e["owner"], e["table_name"], e["column_name"])
                for e in self.query("SELECT owner, table_name, column_name FROM all_encrypted_columns")
            }
        except Exception:
            enc = set()
        for r in rows:
            r["encrypted"] = (r["schema"], r["table"], r["name"]) in enc
        return rows

    def _primary_keys(self) -> list[Row]:
        return self.query(f"""
            SELECT c.owner AS schema, c.table_name AS "TABLE", c.constraint_name AS name,
                   cc.column_name AS "COLUMN", cc.position AS position
            FROM all_constraints c
            JOIN all_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
            {_USER_OWNED.format(col="c.owner")}
            WHERE c.constraint_type = 'P' {self._scope_owner("c.owner")}""")

    def _indexes(self) -> list[Row]:
        return self.query(f"""
            SELECT i.table_owner AS schema, i.table_name AS "TABLE", i.index_name AS index_name,
                   ic.column_name AS "COLUMN", ic.column_position AS position,
                   CASE WHEN i.uniqueness = 'UNIQUE' THEN 1 ELSE 0 END AS is_unique,
                   CASE WHEN EXISTS (SELECT 1 FROM all_constraints k WHERE k.owner = i.table_owner
                        AND k.table_name = i.table_name AND k.constraint_type = 'P'
                        AND k.index_name = i.index_name) THEN 1 ELSE 0 END AS is_primary,
                   0 AS is_clustered
            FROM all_indexes i
            JOIN all_ind_columns ic ON ic.index_owner = i.owner AND ic.index_name = i.index_name
            {_USER_OWNED.format(col="i.table_owner")}
            WHERE i.index_type NOT IN ('LOB', 'CLUSTER') AND i.generated = 'N'
              {self._scope_owner("i.table_owner")}""")

    def _foreign_keys(self) -> list[Row]:
        return self.query(f"""
            SELECT c.owner AS schema, c.table_name AS "TABLE", c.constraint_name AS name,
                   cc.column_name AS "COLUMN", cc.position AS position, r.owner AS ref_schema,
                   r.table_name AS ref_table, rc.column_name AS ref_column, c.delete_rule AS on_delete,
                   NULL AS on_update
            FROM all_constraints c
            JOIN all_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
            JOIN all_constraints r ON r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name
            JOIN all_cons_columns rc ON rc.owner = r.owner AND rc.constraint_name = r.constraint_name
                                     AND rc.position = cc.position
            {_USER_OWNED.format(col="c.owner")}
            WHERE c.constraint_type = 'R' {self._scope_owner("c.owner")}""")

    def _checks(self) -> list[Row]:
        rows = self.query(f"""
            SELECT c.owner AS schema, c.table_name AS "TABLE", c.constraint_name AS name,
                   c.search_condition_vc AS expression
            FROM all_constraints c {_USER_OWNED.format(col="c.owner")}
            WHERE c.constraint_type = 'C' {self._scope_owner("c.owner")}""")
        return [r for r in rows if r.get("expression") and not _NOT_NULL_CHECK.match(str(r["expression"]))]

    def _code_objects(self) -> list[Row]:
        rows = self.query(f"""
            SELECT o.owner AS schema, o.object_name AS name, o.object_type AS kind, NULL AS definition,
                   tr.table_name AS parent
            FROM all_objects o
            {_USER_OWNED.format(col="o.owner")}
            LEFT JOIN all_triggers tr ON o.object_type = 'TRIGGER' AND tr.owner = o.owner
                                      AND tr.trigger_name = o.object_name
            WHERE o.object_type IN ('VIEW','MATERIALIZED VIEW','PROCEDURE','FUNCTION','PACKAGE','TRIGGER',
                                    'SEQUENCE','SYNONYM','TYPE')
              AND o.object_name NOT LIKE 'ISEQ$$%' AND o.object_name NOT LIKE 'BIN$%'
              {self._scope_owner("o.owner")}""")
        for r in rows:
            r["kind"] = str(r["kind"]).lower().replace("materialized view", "view")
        return rows
