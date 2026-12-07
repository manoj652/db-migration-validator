"""Seed the docker-compose demo databases (or the CI service containers).

    docker compose up -d
    python scripts/seed_demo.py            # all
    python scripts/seed_demo.py sqlserver postgres

Connection settings come from the same env vars the demo configs use.
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

SQL = Path(__file__).resolve().parents[1] / "examples" / "sql"
E = os.environ.get


def secret(name: str) -> str:
    """Lab passwords come only from the environment (.env.example), never from code."""
    if name not in os.environ:
        sys.exit(f"Set {name} first (copy .env.example to .env and load it).")
    return os.environ[name]


def wait(fn, what: str, timeout: int = 300):
    start, last = time.time(), None
    while time.time() - start < timeout:
        try:
            return fn()
        except Exception as e:  # server still starting
            last = e
            time.sleep(3)
    raise SystemExit(f"{what} not reachable after {timeout}s: {last}")


def sqlserver() -> None:
    import pyodbc

    driver = E("MSSQL_DRIVER", "ODBC Driver 18 for SQL Server")
    cs = (
        f"DRIVER={{{driver}}};SERVER={E('MSSQL_HOST', 'localhost')},{E('MSSQL_PORT', '1433')};"
        f"UID=sa;PWD={secret('MSSQL_SA_PASSWORD')};Encrypt=yes;TrustServerCertificate=yes"
    )
    conn = wait(lambda: pyodbc.connect(cs, autocommit=True, timeout=5), "SQL Server")
    batches = re.split(r"^\s*GO\s*$", (SQL / "sqlserver_corebanking.sql").read_text(), flags=re.M | re.I)
    cur = conn.cursor()
    for b in batches:
        if b.strip():
            cur.execute(b)
            while cur.nextset():
                pass
    print("seeded SQL Server CoreBanking")


def postgres() -> None:
    import psycopg

    def connect(db: str):
        return psycopg.connect(
            host=E("PG_HOST", "localhost"),
            port=int(E("PG_PORT", "5432")),
            dbname=db,
            user="postgres",
            password=E("PG_PASSWORD", ""),
            autocommit=True,
        )

    with wait(lambda: connect("postgres"), "PostgreSQL") as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = 'corebanking'").fetchone():
            c.execute("CREATE DATABASE corebanking")
    with connect("corebanking") as c:
        c.execute((SQL / "postgres_corebanking.sql").read_text())
        c.execute((SQL / "postgres_loans.sql").read_text())
    print("seeded PostgreSQL corebanking (schemas core, loans)")


def oracle() -> None:
    import oracledb

    dsn = f"{E('ORA_HOST', 'localhost')}:{E('ORA_PORT', '1521')}/{E('ORA_SERVICE', 'FREEPDB1')}"
    conn = wait(
        lambda: oracledb.connect(user="system", password=secret("ORA_PASSWORD"), dsn=dsn),
        "Oracle",
        timeout=600,
    )
    cur = conn.cursor()
    for stmt in re.split(r"^\s*/\s*$", (SQL / "oracle_loans.sql").read_text(), flags=re.M):
        s = "\n".join(line for line in stmt.splitlines() if not line.strip().startswith("--")).strip()
        if s:
            cur.execute(s)
    conn.commit()
    print("seeded Oracle LOANS")


if __name__ == "__main__":
    targets = sys.argv[1:] or ["sqlserver", "postgres", "oracle"]
    for name in targets:
        {"sqlserver": sqlserver, "postgres": postgres, "oracle": oracle}[name]()
