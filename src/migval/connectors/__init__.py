"""Connector registry: one connector per wire engine; every cloud service maps onto one."""

from __future__ import annotations

from ..config import Connection
from .base import Connector, ConnectorError


def get_connector(conn: Connection) -> Connector:
    engine = conn.engine
    if engine == "sqlserver":
        from .sqlserver import SqlServerConnector

        return SqlServerConnector(conn)
    if engine == "oracle":
        from .oracle import OracleConnector

        return OracleConnector(conn)
    if engine == "postgres":
        from .postgres import PostgresConnector

        return PostgresConnector(conn)
    if engine == "redshift":
        from .postgres import RedshiftConnector

        return RedshiftConnector(conn)
    if engine == "mysql":
        from .mysql import MySqlConnector

        return MySqlConnector(conn)
    if engine == "bigquery":
        from .bigquery import BigQueryConnector

        return BigQueryConnector(conn)
    raise ConnectorError(f"No connector for engine '{engine}'")


__all__ = ["Connector", "ConnectorError", "get_connector"]
