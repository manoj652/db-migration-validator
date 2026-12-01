"""Google BigQuery target. A BigQuery *dataset* plays the role of a schema.

Auth uses Application Default Credentials (``gcloud auth application-default login``
or a service-account key in ``GOOGLE_APPLICATION_CREDENTIALS``).
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from .base import Connector, ConnectorError, Row, missing_driver

_PARAM_TYPE = re.compile(r"^(\w+)\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)$")


class BigQueryConnector(Connector):
    engine = "bigquery"
    quote_open = quote_close = "`"
    warehouse = True

    def _connect(self) -> Any:
        try:
            from google.cloud import bigquery
        except ImportError as e:
            raise missing_driver("google-cloud-bigquery", "bigquery") from e
        if not self.conn.project:
            raise ConnectorError("BigQuery needs `project`")
        return bigquery.Client(project=self.conn.project, location=self.conn.location)

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def query(self, sql: str, params: list[Any] | None = None) -> list[Row]:
        from google.cloud import bigquery

        self.open()
        cfg = bigquery.QueryJobConfig(
            query_parameters=[_param(f"p{i}", v) for i, v in enumerate(params or [])]
        )
        job = self._db.query(sql, job_config=cfg)
        return [{k.lower(): v for k, v in r.items()} for r in job.result()]

    def placeholder(self, i: int) -> str:
        return f"@p{i}"

    def table_ref(self, schema: str, table: str) -> str:
        return f"`{self.conn.project}.{schema}.{table}`"

    def sum_expr(self, expr: str) -> str:
        return f"SUM(CAST({expr} AS BIGNUMERIC))"

    def server_version(self) -> str:
        return f"BigQuery ({self.conn.project})"

    def _datasets(self) -> list[str]:
        if self.conn.dataset:
            return [self.conn.dataset]
        scope = getattr(self, "scope", None)
        if scope and scope.schemas:
            return list(scope.schemas)
        self.open()
        return [d.dataset_id for d in self._db.list_datasets()]

    def _each(self, sql_tpl: str) -> list[Row]:
        rows: list[Row] = []
        for ds in self._datasets():
            rows += self.query(sql_tpl.format(ds=f"`{self.conn.project}.{ds}`", name=ds))
        return rows

    def _tables(self) -> list[Row]:
        return self._each("""
            SELECT '{name}' AS schema, t.table_name AS name, s.row_count AS row_estimate,
                   EXISTS(SELECT 1 FROM {ds}.INFORMATION_SCHEMA.COLUMNS c
                          WHERE c.table_name = t.table_name AND c.is_partitioning_column = 'YES') AS partitioned
            FROM {ds}.INFORMATION_SCHEMA.TABLES t LEFT JOIN {ds}.__TABLES__ s ON s.table_id = t.table_name
            WHERE t.table_type = 'BASE TABLE'""")

    def _columns(self) -> list[Row]:
        rows = self._each("""
            SELECT '{name}' AS schema, table_name AS `table`, column_name AS name, ordinal_position AS ordinal,
                   data_type, is_nullable = 'YES' AS nullable, column_default AS `default`,
                   FALSE AS is_identity, is_generated = 'ALWAYS' AS is_computed, collation_name AS collation
            FROM {ds}.INFORMATION_SCHEMA.COLUMNS""")
        for r in rows:
            m = _PARAM_TYPE.match(str(r["data_type"]).strip())
            r["length"] = r["precision"] = r["scale"] = None
            if m:
                base, a, b = m.group(1).upper(), int(m.group(2)), m.group(3)
                r["data_type"] = base
                if base in ("STRING", "BYTES"):
                    r["length"] = a
                else:
                    r["precision"], r["scale"] = a, int(b) if b is not None else 0
            if r.get("default") in ("NULL", None):
                r["default"] = None
        return rows

    def _primary_keys(self) -> list[Row]:
        return self._each("""
            SELECT '{name}' AS schema, k.table_name AS `table`, k.constraint_name AS name,
                   k.column_name AS `column`, k.ordinal_position AS position
            FROM {ds}.INFORMATION_SCHEMA.KEY_COLUMN_USAGE k
            JOIN {ds}.INFORMATION_SCHEMA.TABLE_CONSTRAINTS t USING (constraint_name)
            WHERE t.constraint_type = 'PRIMARY KEY'""")

    def _code_objects(self) -> list[Row]:
        return self._each("""
            SELECT '{name}' AS schema, table_name AS name, 'view' AS kind, view_definition AS definition,
                   CAST(NULL AS STRING) AS parent FROM {ds}.INFORMATION_SCHEMA.VIEWS
            UNION ALL
            SELECT '{name}', routine_name, LOWER(routine_type), routine_definition, CAST(NULL AS STRING)
            FROM {ds}.INFORMATION_SCHEMA.ROUTINES""")


def _param(name: str, v: Any) -> Any:
    from google.cloud import bigquery

    if isinstance(v, bool):
        t = "BOOL"
    elif isinstance(v, int):
        t = "INT64"
    elif isinstance(v, float):
        t = "FLOAT64"
    elif isinstance(v, Decimal):
        t = "BIGNUMERIC"
    elif isinstance(v, datetime):
        t = "TIMESTAMP" if v.tzinfo else "DATETIME"
    elif isinstance(v, date):
        t = "DATE"
    elif isinstance(v, time):
        t = "TIME"
    elif isinstance(v, (bytes, bytearray)):
        t = "BYTES"
    else:
        t, v = "STRING", None if v is None else str(v)
    return bigquery.ScalarQueryParameter(name, t, v)
