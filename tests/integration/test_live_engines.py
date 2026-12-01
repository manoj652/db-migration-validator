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
    out = {}
    for f in result.findings:
        out.setdefault((f.rule, f.object), f)
    return out


@pytest.fixture(scope="module")
def core_result(tmp_path_factory):
    cfg = load_config(CONFIGS / "demo-sqlserver-to-postgres.yaml")
    return validate(cfg, out_dir=tmp_path_factory.mktemp("core"))


@pytest.fixture(scope="module")
def loans_result(tmp_path_factory):
    cfg = load_config(CONFIGS / "demo-oracle-to-postgres.yaml")
    return validate(cfg, out_dir=tmp_path_factory.mktemp("loans"))


def test_sqlserver_catalog_is_captured():
    cfg = load_config(CONFIGS / "demo-sqlserver-to-postgres.yaml")
    with get_connector(cfg.source) as c:
        snap = c.snapshot(cfg.scope)
    t = {x.name: x for x in snap.tables}
    assert set(t) >= {"Customers", "Accounts", "Transactions", "Cards", "AuditTrail"}
    acc = t["Accounts"]
    bal = acc.column("Balance")
    assert (bal.data_type, bal.precision, bal.scale, bal.nullable) == ("decimal", 19, 4, False)
    assert acc.column("AccountId").is_identity
    assert "_CI_" in acc.column("AccountNumber").collation
    assert acc.primary_key == ["AccountId"]
    assert any(i.unique and i.columns == ["AccountNumber"] for i in acc.indexes)
    assert [c.name for c in acc.checks] == ["CK_Accounts_Status"]
    assert t["Transactions"].column("BookingTs").scale == 7
    assert t["Transactions"].column("Amount").data_type == "money"
    kinds = {(o.kind, o.name) for o in snap.code_objects}
    assert {
        ("view", "vw_AccountBalances"),
        ("procedure", "usp_EndOfDay"),
        ("trigger", "trg_Transactions_Audit"),
    } <= kinds


def test_core_banking_findings(core_result):
    f = found(core_result)
    assert ("MV-TBL-MISSING", "dbo.AuditTrail") in f
    assert ("MV-TYPE-SCALE", "dbo.Accounts.Balance") in f
    assert f[("MV-TYPE-PRECISION", "dbo.Transactions.Amount")].severity == Severity.ERROR  # banking policy
    assert f[("MV-TYPE-TZ", "dbo.Transactions.BookingTs")].severity == Severity.ERROR
    assert f[("MV-NULL-RELAXED", "dbo.Accounts.Status")].severity == Severity.ERROR
    assert ("MV-FK-MISSING", "dbo.Transactions") in f
    assert ("MV-PCI-SAD-STORED", "dbo.Cards.CVV2") in f
    assert ("MV-RESIDENCY-OK", "target") in f
    rc = f[("MV-ROWCOUNT", "dbo.Transactions")]
    assert (rc.source, rc.target) == (6000, 5990)
    assert ("MV-SAMPLE-DIFF", "dbo.Accounts.Balance") in f  # rounded to 2 decimals
    # control totals
    recon = {r["name"]: r for r in core_result.metadata["reconciliation"]}
    assert not recon["Ledger balance by currency"]["passed"]
    assert not recon["Transaction volume by currency and type"]["passed"]
    assert recon["Cards by status"]["passed"]
    breaks = [x for x in core_result.findings if x.rule == "MV-RECON-MISMATCH"]
    assert any("CurrencyCode=INR" in x.message and "Balance" in x.message for x in breaks)
    # sensitive values never reach the report in clear text
    text = str([x.to_dict() for x in core_result.findings])
    assert "4111110000000001" not in text and "ABCDE0001F" not in text


def test_oracle_catalog_is_captured():
    cfg = load_config(CONFIGS / "demo-oracle-to-postgres.yaml")
    with get_connector(cfg.source) as c:
        snap = c.snapshot(cfg.scope)
    loans = next(t for t in snap.tables if t.name == "LOAN_ACCOUNTS")
    assert loans.column("PRINCIPAL_AMT").precision == 18 and loans.column("PRINCIPAL_AMT").scale == 2
    assert loans.column("REVIEW_SEQ").precision is None
    assert loans.primary_key == ["LOAN_ID"]
    assert [c.name for c in loans.checks] == ["LOAN_RATE_CK"]  # NOT NULL checks filtered out
    kinds = {(o.kind, o.name) for o in snap.code_objects}
    assert ("package", "LOAN_PKG") in kinds and ("procedure", "PROC_RECALC_SCHEDULE") in kinds


def test_oracle_loans_findings(loans_result):
    f = found(loans_result)
    assert f[("MV-TYPE-TIME-DROPPED", "LOANS.LOAN_ACCOUNTS.DISBURSED_ON")].severity == Severity.WARNING
    assert ("MV-SAMPLE-DIFF", "LOANS.LOAN_ACCOUNTS.DISBURSED_ON") in f  # the data proves the 12:00 was lost
    assert ("MV-TYPE-UNBOUNDED", "LOANS.LOAN_ACCOUNTS.REVIEW_SEQ") in f
    assert ("MV-CODE-NOEQUIV", "LOANS.LOAN_PKG") in f
    assert ("MV-CODE-MISSING", "LOANS.PROC_RECALC_SCHEDULE") in f
    assert not any(r == "MV-ROWCOUNT" for r, _ in f)
    recon = {r["name"]: r for r in loans_result.metadata["reconciliation"]}
    assert recon["Loan book by product"]["passed"] and recon["Repayment schedule total"]["passed"]
    assert recon["Loan book by product"]["groups_matched"] == 3
    # PAN_NUMBER values are masked wherever they appear
    assert "ABCDE0001F" not in str([x.to_dict() for x in loans_result.findings])
