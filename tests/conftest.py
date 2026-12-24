from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from migval.config import Connection
from migval.connectors.base import Connector
from migval.models import Snapshot

SAMPLES = Path(__file__).resolve().parents[1] / "examples" / "samples"


CORE_SRC = SAMPLES / "sqlserver_corebanking.json"
CORE_TGT = SAMPLES / "aurora_postgres_corebanking.json"
LOANS_SRC = SAMPLES / "oracle_loans.json"
LOANS_TGT = SAMPLES / "alloydb_loans.json"


@pytest.fixture
def sqlserver_src() -> Snapshot:
    return Snapshot.load(CORE_SRC)


@pytest.fixture
def aurora_tgt() -> Snapshot:
    return Snapshot.load(CORE_TGT)


@pytest.fixture
def oracle_src() -> Snapshot:
    return Snapshot.load(LOANS_SRC)


@pytest.fixture
def alloydb_tgt() -> Snapshot:
    return Snapshot.load(LOANS_TGT)


@pytest.fixture
def nameless(tmp_path, monkeypatch) -> str:
    """Run as a user with no name, like `docker run --user 10001`. Returns what the evidence should say.

    The lookup itself is real, so it fails the way it does on this system and Python version. `tmp_path` comes
    first because pytest won't use a temporary folder that belongs to another user id.
    """
    for var in ("LOGNAME", "USER", "LNAME", "USERNAME"):
        monkeypatch.delenv(var, raising=False)
    if not hasattr(os, "getuid"):  # Windows has no user ids, but it knows the account without the variables
        return os.getlogin()
    monkeypatch.setattr(os, "getuid", lambda: 1000680000)  # not in /etc/passwd, and as long as ids get
    return "uid-1000680000"


class SqliteConnector(Connector):
    """A real DB-API connector over SQLite, used to exercise the data-validation path end to end."""

    engine = "postgres"

    def __init__(self, path: str):
        super().__init__(Connection(engine="postgres", database=path))
        self.path = path

    def _connect(self):
        return sqlite3.connect(self.path, check_same_thread=False)

    def placeholder(self, i: int) -> str:
        return "?"

    def server_version(self) -> str:
        return "SQLite " + sqlite3.sqlite_version

    def _tables(self):
        rows = self.query("SELECT name FROM sqlite_master WHERE type = 'table'")
        return [
            {"schema": "main", "name": r["name"], "row_estimate": None, "partitioned": False} for r in rows
        ]

    def _columns(self):
        out = []
        for t in self._tables():
            for r in self.query(f"PRAGMA table_info('{t['name']}')"):
                out.append(
                    {
                        "schema": "main",
                        "table": t["name"],
                        "name": r["name"],
                        "ordinal": r["cid"] + 1,
                        "data_type": r["type"].lower(),
                        "nullable": not r["notnull"],
                        "length": None,
                        "precision": None,
                        "scale": None,
                        "default": r["dflt_value"],
                        "is_identity": False,
                        "is_computed": False,
                        "collation": None,
                    }
                )
        return out

    def _primary_keys(self):
        out = []
        for t in self._tables():
            for r in self.query(f"PRAGMA table_info('{t['name']}')"):
                if r["pk"]:
                    out.append(
                        {
                            "schema": "main",
                            "table": t["name"],
                            "name": f"pk_{t['name']}",
                            "column": r["name"],
                            "position": r["pk"],
                        }
                    )
        return out


@pytest.fixture
def sqlite_pair(tmp_path):
    src, tgt = tmp_path / "src.db", tmp_path / "tgt.db"
    for path, rows in ((src, 5), (tgt, 4)):
        con = sqlite3.connect(path)
        con.execute(
            "CREATE TABLE orders (order_id integer PRIMARY KEY, customer text NOT NULL, "
            "amount numeric, placed_at text)"
        )
        data = [
            (1, "ACME", 10.5, "2026-01-01"),
            (2, "Globex", 20.0, "2026-01-02"),
            (3, "Initech", 30.25, "2026-01-03"),
            (4, "Umbrella", 40.0, "2026-01-04"),
            (5, "Hooli", 50.0, "2026-01-05"),
        ][:rows]
        if path == tgt:
            data[1] = (2, "Globex", 21.0, "2026-01-02")  # amount drifted in the target
        con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", data)
        con.commit()
        con.close()
    return str(src), str(tgt)
