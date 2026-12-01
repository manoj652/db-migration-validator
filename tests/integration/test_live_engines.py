"""Live tests against real SQL Server, Oracle and PostgreSQL (docker compose or CI services).

docker compose up -d && python scripts/seed_demo.py
MIGVAL_IT=1 pytest tests/integration -v
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from migval.config import load_config
from migval.connectors import get_connector
from migval.findings import Severity
from migval.runner import validate

pytestmark = pytest.mark.skipif(not os.environ.get("MIGVAL_IT"), reason="set MIGVAL_IT=1 with live databases")
CONFIGS = Path(__file__).resolve().parents[2] / "examples" / "configs"


def found(result):
    return {(f.rule, f.object): f for f in result.findings}


@pytest.fixture(scope="module")
def sqlserver_result(tmp_path_factory):
    cfg = load_config(CONFIGS / "demo-sqlserver-to-postgres.yaml")
    return validate(cfg, out_dir=tmp_path_factory.mktemp("mssql"))


@pytest.fixture(scope="module")
def oracle_result(tmp_path_factory):
    cfg = load_config(CONFIGS / "demo-oracle-to-postgres.yaml")
    return validate(cfg, out_dir=tmp_path_factory.mktemp("ora"))


def test_sqlserver_catalog_is_captured():
    cfg = load_config(CONFIGS / "demo-sqlserver-to-postgres.yaml")
    with get_connector(cfg.source) as c:
        snap = c.snapshot(cfg.scope)
    t = {x.name: x for x in snap.tables}
    assert set(t) >= {"Customers", "Orders", "Shippers", "AuditLog"}
    cust = t["Customers"]
    email = cust.column("Email")
    assert (email.data_type, email.length, email.nullable) == ("nvarchar", 320, False)
    assert cust.column("CustomerID").is_identity
    assert cust.column("CreatedAt").scale == 7
    assert "_CI_" in email.collation
    assert cust.primary_key == ["CustomerID"]
    assert any(i.unique and i.columns == ["Email"] for i in cust.indexes)
    fks = {f.name: f for f in t["Orders"].foreign_keys}
    assert fks["FK_Orders_Shippers"].on_delete == "SET NULL"
    assert [c.name for c in t["Orders"].checks] == ["CK_Orders_Total"]
    kinds = {(o.kind, o.name) for o in snap.code_objects}
    assert {
        ("view", "vw_CustomerOrders"),
        ("procedure", "usp_ArchiveOrders"),
        ("trigger", "trg_Orders_Audit"),
    } <= kinds


def test_sqlserver_to_postgres_findings(sqlserver_result):
    f = found(sqlserver_result)
    assert ("MV-TBL-MISSING", "dbo.AuditLog") in f
    assert ("MV-TYPE-LENGTH", "dbo.Customers.Email") in f
    assert ("MV-TYPE-SCALE", "dbo.Orders.OrderTotal") in f
    assert ("MV-TYPE-TIME-DROPPED", "dbo.Orders.OrderDate") in f
    assert ("MV-NULL-RELAXED", "dbo.Orders.Status") in f
    assert ("MV-FK-MISSING", "dbo.Orders") in f
    assert ("MV-IDX-MISSING", "dbo.Orders") in f
    assert ("MV-IDENTITY-LOST", "dbo.Shippers.ShipperID") in f
    assert ("MV-CODE-MISSING", "dbo.trg_Orders_Audit") in f
    rc = f[("MV-ROWCOUNT", "dbo.Orders")]
    assert (rc.source, rc.target) == (5000, 4990)
    assert ("MV-PROFILE-SUM", "dbo.Orders.OrderTotal") in f  # money rounded to 2 places
    assert ("MV-SAMPLE-DIFF", "dbo.Orders.OrderDate") in f  # 08:30 dropped by date
    assert not any(o == "dbo.Customers" and r == "MV-ROWCOUNT" for r, o in f)
    assert sqlserver_result.counts()["error"] >= 8


def test_oracle_catalog_is_captured():
    cfg = load_config(CONFIGS / "demo-oracle-to-postgres.yaml")
    with get_connector(cfg.source) as c:
        snap = c.snapshot(cfg.scope)
    emp = next(t for t in snap.tables if t.name == "EMPLOYEES")
    assert emp.column("SALARY").precision == 8 and emp.column("SALARY").scale == 2
    assert emp.column("BONUS").precision is None
    assert emp.column("UPDATED_AT").data_type == "TIMESTAMP WITH TIME ZONE"
    assert emp.primary_key == ["EMPLOYEE_ID"]
    assert {fk.name for fk in emp.foreign_keys} == {"EMP_MANAGER_FK", "EMP_DEPT_FK"}
    assert [c.name for c in emp.checks] == ["EMP_SALARY_MIN"]  # NOT NULL checks filtered out
    kinds = {(o.kind, o.name) for o in snap.code_objects}
    assert ("package", "EMP_PKG") in kinds and ("trigger", "UPDATE_JOB_HISTORY") in kinds


def test_oracle_to_postgres_findings(oracle_result):
    f = found(oracle_result)
    assert f[("MV-TYPE-TIME-DROPPED", "HR.EMPLOYEES.HIRE_DATE")].severity == Severity.WARNING
    assert ("MV-SAMPLE-DIFF", "HR.EMPLOYEES.HIRE_DATE") in f  # 09:00 time of day lost
    assert ("MV-TYPE-UNBOUNDED", "HR.EMPLOYEES.BONUS") in f
    assert ("MV-CHECK-MISSING", "HR.EMPLOYEES") in f
    assert ("MV-CODE-MISSING", "HR.UPDATE_JOB_HISTORY") in f
    assert ("MV-CODE-NOEQUIV", "HR.EMP_PKG") in f
    assert not any(r == "MV-ROWCOUNT" for r, _ in f)
