"""Password-less cloud authentication.

* ``aws_iam``   - RDS / Aurora IAM database auth token, or Redshift temporary credentials (boto3)
* ``gcp_adc``   - Cloud SQL / AlloyDB IAM database auth with Application Default Credentials
* ``azure_ad``  - Microsoft Entra ID token for Azure Database for PostgreSQL / MySQL
  (SQL Server family uses the ODBC ``Authentication=`` keyword instead, see sqlserver.py)
"""

from __future__ import annotations

from ..config import Connection
from .base import ConnectorError, missing_driver


def resolve_password(c: Connection) -> str | None:
    if c.auth in ("password", "windows"):
        return c.password
    if c.auth == "aws_iam":
        return _aws_token(c)
    if c.auth == "gcp_adc":
        return _gcp_token()
    if c.auth == "azure_ad":
        return _azure_token()
    raise ConnectorError(f"Unsupported auth '{c.auth}'")


def _aws_token(c: Connection) -> str:
    try:
        import boto3
    except ImportError as e:
        raise missing_driver("boto3", "aws") from e
    if not c.region:
        raise ConnectorError("auth: aws_iam needs `region`")
    if c.engine == "redshift":
        client = boto3.client("redshift", region_name=c.region)
        cluster = c.options.get("cluster_identifier") or (c.host or "").split(".")[0]
        creds = client.get_cluster_credentials(
            DbUser=c.username, DbName=c.database, ClusterIdentifier=cluster, AutoCreate=False
        )
        c.username = creds["DbUser"]
        return creds["DbPassword"]
    client = boto3.client("rds", region_name=c.region)
    return client.generate_db_auth_token(
        DBHostname=c.host, Port=c.port, DBUsername=c.username, Region=c.region
    )


def _gcp_token() -> str:
    try:
        import google.auth
        import google.auth.transport.requests
    except ImportError as e:
        raise missing_driver("google-auth", "bigquery") from e
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/sqlservice.login"])
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def _azure_token() -> str:
    try:
        from azure.identity import DefaultAzureCredential
    except ImportError as e:
        raise missing_driver("azure-identity", "azure") from e
    return DefaultAzureCredential().get_token("https://ossrdbms-aad.database.windows.net/.default").token
