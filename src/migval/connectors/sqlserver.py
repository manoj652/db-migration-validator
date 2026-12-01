"""SQL Server family: on-prem SQL Server, Amazon RDS for SQL Server, Cloud SQL for SQL Server,
Azure SQL Database, Azure SQL Managed Instance and Azure Synapse dedicated SQL pools."""

from __future__ import annotations

import struct
from datetime import datetime, timedelta, timezone
from typing import Any

from .base import Connector, ConnectorError, Row, missing_driver

SQL_SS_TIMESTAMPOFFSET = -155


def decode_datetimeoffset(raw: bytes | None) -> datetime | None:
    """SQL_SS_TIMESTAMPOFFSET_STRUCT: year, month, day, hour, minute, second (int16), fraction in ns (uint32),
    tz hour, tz minute (int16)."""
    if raw is None:
        return None
    y, mo, d, h, mi, s, ns, tzh, tzm = struct.unpack("<6hI2h", raw)
    return datetime(y, mo, d, h, mi, s, ns // 1000, timezone(timedelta(hours=tzh, minutes=tzm)))


_SIZED = "('char','varchar','nchar','nvarchar','binary','varbinary')"
_TIMEY = "('time','datetime2','datetimeoffset')"

# Resolve alias types (sysname, user-defined types) to their base type; keep CLR types (geography...).
_TYPE = (
    "CASE WHEN ty.is_assembly_type = 1 THEN ty.name "
    "WHEN ty.user_type_id <> ty.system_type_id THEN COALESCE(bt.name, ty.name) ELSE ty.name END"
)

_OBJECT_KINDS = {
    "V": "view",
    "P": "procedure",
    "PC": "procedure",
    "FN": "function",
    "IF": "function",
    "TF": "function",
    "FS": "function",
    "FT": "function",
    "TR": "trigger",
    "SO": "sequence",
    "SN": "synonym",
}


class SqlServerConnector(Connector):
    engine = "sqlserver"
    quote_open, quote_close = "[", "]"

    def __init__(self, conn: Any):
        super().__init__(conn)
        self.warehouse = conn.service == "synapse-dedicated-pool"

    def _connect(self) -> Any:
        try:
            import pyodbc
        except ImportError as e:
            raise missing_driver("pyodbc", "sqlserver") from e
        c = self.conn
        opts = {k.lower(): v for k, v in c.options.items()}
        driver = opts.pop("driver", "ODBC Driver 18 for SQL Server")
        parts = [f"DRIVER={{{driver}}}", f"SERVER={c.host},{c.port}", f"DATABASE={c.database}"]
        if c.auth == "windows":
            parts.append("Trusted_Connection=yes")
        elif c.auth == "azure_ad":
            # ActiveDirectoryDefault / ActiveDirectoryInteractive / ActiveDirectoryMsi / ActiveDirectoryServicePrincipal
            parts.append(f"Authentication={opts.pop('authentication', 'ActiveDirectoryDefault')}")
            if c.username:
                parts.append(f"UID={c.username}")
            if c.password:
                parts.append(f"PWD={{{c.password}}}")
        else:
            parts += [f"UID={c.username}", f"PWD={{{c.password or ''}}}"]
        opts.setdefault("encrypt", "yes")
        opts.setdefault("trustservercertificate", "no")
        timeout = int(opts.pop("timeout", 30))
        parts += [f"{k}={v}" for k, v in opts.items()]
        try:
            db = pyodbc.connect(";".join(parts), timeout=timeout, autocommit=True)
        except pyodbc.Error as e:  # pragma: no cover - needs a server
            raise ConnectorError(f"SQL Server connection failed: {e}") from e
        # pyodbc cannot decode datetimeoffset natively (ODBC type -155).
        db.add_output_converter(SQL_SS_TIMESTAMPOFFSET, decode_datetimeoffset)
        return db

    def placeholder(self, i: int) -> str:
        return "?"

    def limit(self, sql: str, n: int) -> str:
        return sql.replace("SELECT ", f"SELECT TOP ({int(n)}) ", 1)

    def length_fn(self, expr: str) -> str:
        return f"LEN({expr})"

    def row_count(self, schema: str, table: str) -> int:
        return int(self.scalar(f"SELECT COUNT_BIG(*) AS n FROM {self.table_ref(schema, table)}"))

    def server_version(self) -> str:
        v = str(self.scalar("SELECT @@VERSION AS v") or "")
        return v.splitlines()[0].strip() if v else ""

    # ------------------------------------------------------------------ catalog
    def _tables(self) -> list[Row]:
        return self.query(f"""
            SELECT s.name AS [schema], t.name AS name,
                   (SELECT SUM(p.rows) FROM sys.partitions p
                     WHERE p.object_id = t.object_id AND p.index_id IN (0, 1)) AS row_estimate,
                   CASE WHEN EXISTS (SELECT 1 FROM sys.partitions p
                     WHERE p.object_id = t.object_id AND p.partition_number > 1) THEN 1 ELSE 0 END AS partitioned
            FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id
            WHERE t.is_ms_shipped = 0 {self._schema_filter("s.name", self.scope)}""")

    def _encrypted_expr(self) -> str:
        """Always Encrypted exists from SQL Server 2016; older catalogs lack the column."""
        has = self.scalar(
            "SELECT COUNT(*) AS n FROM sys.all_columns "
            "WHERE object_id = OBJECT_ID('sys.columns') AND name = 'encryption_type'"
        )
        return "CASE WHEN c.encryption_type IS NOT NULL THEN 1 ELSE 0 END" if has else "0"

    def _columns(self) -> list[Row]:
        enc = self._encrypted_expr()
        return self.query(f"""
            SELECT s.name AS [schema], t.name AS [table], c.name AS name, c.column_id AS ordinal,
                   {_TYPE} AS data_type, c.is_nullable AS nullable,
                   CASE WHEN {_TYPE} IN {_SIZED}
                        THEN CASE WHEN c.max_length = -1 THEN -1
                                  WHEN {_TYPE} IN ('nchar','nvarchar') THEN c.max_length / 2
                                  ELSE c.max_length END END AS length,
                   CASE WHEN {_TYPE} IN ('decimal','numeric','float') THEN c.precision END AS [precision],
                   CASE WHEN {_TYPE} IN ('decimal','numeric') OR {_TYPE} IN {_TIMEY} THEN c.scale END AS scale,
                   dc.definition AS [default], c.is_identity AS is_identity, c.is_computed AS is_computed,
                   c.collation_name AS collation, {enc} AS encrypted
            FROM sys.columns c
            JOIN sys.tables t ON t.object_id = c.object_id
            JOIN sys.schemas s ON s.schema_id = t.schema_id
            JOIN sys.types ty ON ty.user_type_id = c.user_type_id
            LEFT JOIN sys.types bt ON bt.user_type_id = ty.system_type_id
            LEFT JOIN sys.default_constraints dc ON dc.object_id = c.default_object_id
            WHERE t.is_ms_shipped = 0 {self._schema_filter("s.name", self.scope)}""")

    def _indexes(self) -> list[Row]:
        return self.query(f"""
            SELECT s.name AS [schema], t.name AS [table], i.name AS index_name, c.name AS [column],
                   ic.key_ordinal AS position, i.is_unique AS is_unique, i.is_primary_key AS is_primary,
                   CASE WHEN i.type = 1 THEN 1 ELSE 0 END AS is_clustered
            FROM sys.indexes i
            JOIN sys.tables t ON t.object_id = i.object_id
            JOIN sys.schemas s ON s.schema_id = t.schema_id
            JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
            JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
            WHERE t.is_ms_shipped = 0 AND i.type > 0 AND i.is_hypothetical = 0
              AND ic.is_included_column = 0 {self._schema_filter("s.name", self.scope)}""")

    def _foreign_keys(self) -> list[Row]:
        return self.query(f"""
            SELECT s.name AS [schema], t.name AS [table], fk.name AS name, pc.name AS [column],
                   fkc.constraint_column_id AS position, rs.name AS ref_schema, rt.name AS ref_table,
                   rc.name AS ref_column, fk.delete_referential_action_desc AS on_delete,
                   fk.update_referential_action_desc AS on_update
            FROM sys.foreign_keys fk
            JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id = fk.object_id
            JOIN sys.tables t ON t.object_id = fk.parent_object_id
            JOIN sys.schemas s ON s.schema_id = t.schema_id
            JOIN sys.columns pc ON pc.object_id = fkc.parent_object_id AND pc.column_id = fkc.parent_column_id
            JOIN sys.tables rt ON rt.object_id = fk.referenced_object_id
            JOIN sys.schemas rs ON rs.schema_id = rt.schema_id
            JOIN sys.columns rc ON rc.object_id = fkc.referenced_object_id AND rc.column_id = fkc.referenced_column_id
            WHERE 1 = 1 {self._schema_filter("s.name", self.scope)}""")

    def _checks(self) -> list[Row]:
        return self.query(f"""
            SELECT s.name AS [schema], t.name AS [table], cc.name AS name, cc.definition AS expression
            FROM sys.check_constraints cc
            JOIN sys.tables t ON t.object_id = cc.parent_object_id
            JOIN sys.schemas s ON s.schema_id = t.schema_id
            WHERE 1 = 1 {self._schema_filter("s.name", self.scope)}""")

    def _code_objects(self) -> list[Row]:
        rows = self.query(f"""
            SELECT s.name AS [schema], o.name AS name, RTRIM(o.type) AS kind, m.definition AS definition,
                   OBJECT_NAME(o.parent_object_id) AS parent
            FROM sys.objects o
            JOIN sys.schemas s ON s.schema_id = o.schema_id
            LEFT JOIN sys.sql_modules m ON m.object_id = o.object_id
            WHERE o.is_ms_shipped = 0
              AND o.type IN ('V','P','PC','FN','IF','TF','FS','FT','TR','SO','SN')
              {self._schema_filter("s.name", self.scope)}""")
        for r in rows:
            r["kind"] = _OBJECT_KINDS.get(str(r["kind"]).strip(), "other")
        return rows
