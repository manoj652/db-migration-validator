"""Banking controls: sensitive data, residency, policy escalation, reconciliation, masking, evidence."""

import getpass
import json
import os
import sqlite3

import pytest
from conftest import CORE_SRC, CORE_TGT, LOANS_SRC, LOANS_TGT, SqliteConnector

from migval.compare.data import DataComparator
from migval.compare.naming import NameMatcher
from migval.compare.recon import run_reconciliations
from migval.config import Checks, Config, Connection, Mapping, Reconciliation
from migval.evidence import os_user, verify, write_manifest
from migval.findings import Result, Severity
from migval.governance import detect_region, is_monetary
from migval.models import Snapshot
from migval.runner import validate
from migval.sensitive import classify, mask


def cfg(**kw) -> Config:
    base = dict(
        source=Connection(engine="sqlserver"), target=Connection(platform="aws", service="aurora-postgresql")
    )
    base.update(kw)
    return Config(**base)


@pytest.mark.parametrize(
    ("name", "klass"),
    [
        ("CVV2", "card_security_code"),
        ("cvc", "card_security_code"),
        ("PinBlock", "pin_or_track_data"),
        ("CardNumber", "card_number"),
        ("PAN", "card_number"),
        ("AccountNumber", "account_number"),
        ("IBAN", "account_number"),
        ("NationalId", "national_id"),
        ("SSN", "national_id"),
        ("AadhaarNo", "national_id"),
        ("PAN_NUMBER", "national_id"),
        ("DateOfBirth", "date_of_birth"),
        ("MobileNumber", "contact_details"),
        ("PinCode", "contact_details"),
        ("FullName", "personal_name"),
        ("PasswordHash", "credential"),
        ("Balance", None),
        ("CurrencyCode", None),
        ("BranchCode", None),
        ("Spinner", None),
        ("Pinned", None),
    ],
)
def test_classify(name, klass):
    s = classify(name)
    assert (s.klass if s else None) == klass


def test_mask_hides_all_but_last_four_and_keeps_equality():
    a, b = mask("4111111111111111"), mask("4111111111111111")
    assert a == b and a.startswith("•") and "1111 #" in a and "411111" not in a
    assert mask("4111111111111112") != a
    assert mask(None) == "NULL"


def test_region_detection():
    assert (
        detect_region(
            Connection(
                platform="aws",
                service="aurora-postgresql",
                host="core.cluster-abc.ap-south-1.rds.amazonaws.com",
            )
        )
        == "ap-south-1"
    )
    assert (
        detect_region(
            Connection(platform="aws", service="redshift", host="dw.abc.eu-west-2.redshift.amazonaws.com")
        )
        == "eu-west-2"
    )
    assert (
        detect_region(
            Connection(platform="azure", service="azure-sql-database", host="x.database.windows.net")
        )
        is None
    )
    assert (
        detect_region(Connection(platform="azure", service="azure-sql-database", region="centralindia"))
        == "centralindia"
    )


def test_monetary_detection():
    assert is_monetary("Amount", None) and is_monetary("AvailableBalance", None) and is_monetary("x", "money")
    assert is_monetary("EMI_AMT", None) and is_monetary("interest_rate", None)
    assert not is_monetary("WeightKg", "decimal(8,3)") and not is_monetary("ReviewSeq", None)


def run_core(**kw):
    c = cfg(policy="banking", mapping=Mapping(schemas={"dbo": "core"}, snake_case=True), **kw)
    return validate(c, CORE_SRC, CORE_TGT)


def found(r):
    return {(f.rule, f.object): f for f in r.findings}


def test_core_banking_under_banking_policy():
    r = run_core(residency={"allowed_regions": ["ap-south-1", "ap-south-2"]})
    f = found(r)
    # sensitive data
    assert f[("MV-PCI-SAD-STORED", "dbo.Cards.CVV2")].severity == Severity.ERROR
    assert f[("MV-ENCRYPTION-LOST", "dbo.Customers.NationalId")].severity == Severity.ERROR
    assert f[("MV-ENCRYPTION-LOST", "dbo.Cards.CardNumber")].severity == Severity.ERROR
    inv = {s["object"]: s for s in r.metadata["sensitive"]}
    assert inv["dbo.Cards.CVV2"]["category"] == "PCI-SAD"
    assert r.metadata["sensitive"][0]["category"] == "PCI-SAD"  # worst first
    assert "dbo.Customers.Email" in inv and "dbo.Accounts.AccountNumber" in inv
    # residency
    assert f[("MV-RESIDENCY", "target")].severity == Severity.ERROR
    assert r.metadata["residency"]["ok"] is False
    # escalations
    for key in [
        ("MV-TYPE-PRECISION", "dbo.Transactions.Amount"),
        ("MV-TYPE-TZ", "dbo.Transactions.BookingTs"),
        ("MV-NULL-RELAXED", "dbo.Accounts.Status"),
        ("MV-IDENTITY-LOST", "dbo.Transactions.TxnId"),
        ("MV-CHECK-MISSING", "dbo.Accounts"),
        ("MV-CODE-MISSING", "dbo.trg_Transactions_Audit"),
        ("MV-COLLATION-CI", "*"),
    ]:
        assert f[key].severity == Severity.ERROR, key
        assert "banking policy" in f[key].message
    # not escalated: a missing procedure or index is a decision, not a blocker
    assert f[("MV-CODE-MISSING", "dbo.usp_EndOfDay")].severity == Severity.WARNING
    assert f[("MV-IDX-MISSING", "dbo.Transactions")].severity == Severity.WARNING
    assert r.metadata["policy_escalations"] >= 7
    assert not r.passed()


def test_standard_policy_does_not_escalate():
    c = cfg(mapping=Mapping(schemas={"dbo": "core"}, snake_case=True))
    f = found(validate(c, CORE_SRC, CORE_TGT))
    assert f[("MV-TYPE-PRECISION", "dbo.Transactions.Amount")].severity == Severity.WARNING
    assert ("MV-RESIDENCY", "target") not in f  # no allowed_regions configured


def test_residency_approved_and_unknown(tmp_path):
    r = validate(cfg(policy="banking", residency={"allowed_regions": ["asia-south1"]}), LOANS_SRC, LOANS_TGT)
    assert ("MV-RESIDENCY-OK", "target") in found(r) and r.passed()
    c = cfg(
        target=Connection(platform="azure", service="azure-postgresql-flexible"),
        residency={"allowed_regions": ["centralindia"]},
    )
    t = Snapshot.load(LOANS_TGT)
    t.region = None
    t.save(tmp_path / "t.json")
    r = validate(c, LOANS_SRC, tmp_path / "t.json")
    assert found(r)[("MV-RESIDENCY-UNKNOWN", "target")].severity == Severity.WARNING


def test_banking_policy_turns_on_exact_data_checks():
    c = cfg(policy="banking", checks={"row_count_tolerance_pct": 5})
    assert c.checks.column_profile and c.checks.sample_rows == 500 and c.checks.row_count_tolerance_pct == 0
    c = cfg(policy="banking", checks={"column_profile": False})
    assert c.checks.column_profile is False  # explicit config wins


# --------------------------------------------------------------------------- reconciliation (live SQLite)
@pytest.fixture
def ledger(tmp_path):
    paths = []
    for name, rows in (
        ("src", [("INR", "100.10"), ("INR", "200.20"), ("USD", "50.00"), ("EUR", "9.99")]),
        ("tgt", [("INR", "100.10"), ("INR", "200.21"), ("USD", "50.00"), ("GBP", "1.00")]),
    ):
        p = tmp_path / f"{name}.db"
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE accounts (account_id integer PRIMARY KEY, currency text, balance text)")
        con.executemany("INSERT INTO accounts (currency, balance) VALUES (?, ?)", rows)
        con.commit()
        con.close()
        paths.append(str(p))
    return paths


def test_reconciliation_by_currency(ledger):
    s_path, t_path = ledger
    with SqliteConnector(s_path) as s, SqliteConnector(t_path) as t:
        src, tgt = s.snapshot(), t.snapshot()
        rule = Reconciliation(
            name="Balance by currency", table="main.accounts", group_by=["currency"], sum=["balance"]
        )
        findings, summary = run_reconciliations([rule], src, tgt, NameMatcher(Mapping()), s, t)
    by = {(f.rule, f.message.split("[")[1].split("]")[0] if "[" in f.message else ""): f for f in findings}
    assert by[("MV-RECON-MISMATCH", "currency=INR")].target.endswith("balance=300.31")
    assert ("MV-RECON-GROUP-MISSING", "currency=EUR") in by
    assert ("MV-RECON-GROUP-MISSING", "currency=GBP") in by
    assert ("MV-RECON-MISMATCH", "currency=USD") not in by
    s0 = summary[0]
    assert s0["groups_matched"] == 1 and not s0["passed"] and s0["count_source"] == 4
    assert s0["totals"][0]["equal"] is False


def test_reconciliation_passes_when_equal(ledger):
    s_path, _ = ledger
    with SqliteConnector(s_path) as s, SqliteConnector(s_path) as t:
        src = s.snapshot()
        rule = Reconciliation(name="Ledger", table="main.accounts", group_by=["currency"], sum=["balance"])
        findings, summary = run_reconciliations([rule], src, src, NameMatcher(Mapping()), s, t)
    assert [f.rule for f in findings] == ["MV-RECON-PASS"] and summary[0]["passed"]


def test_sampled_sensitive_values_are_masked(tmp_path):
    paths = []
    for name, card in (("s", "4111111111111111"), ("t", "4111111111110000")):
        p = tmp_path / f"{name}.db"
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE cards (card_id integer PRIMARY KEY, card_number varchar, status varchar)")
        con.execute("INSERT INTO cards VALUES (1, ?, 'A')", (card,))
        con.commit()
        con.close()
        paths.append(str(p))
    with SqliteConnector(paths[0]) as s, SqliteConnector(paths[1]) as t:
        src, tgt = s.snapshot(), t.snapshot()
    result = Result("s", "t")
    DataComparator(
        src,
        tgt,
        NameMatcher(Mapping()),
        Checks(sample_rows=5, row_counts=False),
        lambda: SqliteConnector(paths[0]),
        lambda: SqliteConnector(paths[1]),
        sensitive={"main.cards.card_number"},
    ).run([(src.tables[0], tgt.tables[0])], result)
    diff = next(f for f in result.findings if f.rule == "MV-SAMPLE-DIFF")
    text = json.dumps(diff.source)
    assert "4111111111111111" not in text and "1111 #" in text and "0000 #" in text


# --------------------------------------------------------------------------- evidence
def test_evidence_manifest_signed_and_tamper_evident(tmp_path, monkeypatch):
    monkeypatch.setenv("MIGVAL_SIGNING_KEY", "s3cret-key")
    c = cfg(policy="banking", source=Connection(engine="sqlserver", password="hunter2"))
    r = validate(c, LOANS_SRC, LOANS_TGT, out_dir=tmp_path)
    (tmp_path / "report.json").write_text(json.dumps(r.to_dict()), encoding="utf-8")
    m = write_manifest(r, c, tmp_path, [tmp_path / "report.json"])
    body = json.loads(m.read_text())
    assert body["signature"]["alg"] == "HMAC-SHA256"
    assert body["config"]["source"]["password"] == "***" and "hunter2" not in m.read_text()
    assert {f["path"] for f in body["files"]} == {
        "report.json",
        "source_snapshot.json",
        "target_snapshot.json",
    }
    assert verify(tmp_path, "s3cret-key") == []
    assert verify(tmp_path, "wrong-key") == ["signature mismatch: manifest was altered or the key is wrong"]
    (tmp_path / "report.json").write_text("{}", encoding="utf-8")
    assert verify(tmp_path, "s3cret-key") == ["modified file: report.json"]


@pytest.mark.parametrize("error", [OSError, KeyError, ImportError])
def test_os_user_is_a_name_or_a_number_but_never_a_guess(error, monkeypatch):
    def fail():
        raise error  # which one it is depends on the Python version and the system

    monkeypatch.setattr(getpass, "getuser", lambda: "asha")
    assert os_user() == "asha"
    monkeypatch.setattr(getpass, "getuser", fail)
    monkeypatch.setattr(os, "getuid", lambda: 10001, raising=False)
    assert os_user() == "uid-10001"
    monkeypatch.delattr(os, "getuid")  # Windows
    monkeypatch.setattr(os, "getlogin", lambda: "ASHA")
    assert os_user() == "ASHA"
    monkeypatch.setattr(os, "getlogin", lambda: (_ for _ in ()).throw(OSError))
    assert os_user() is None
