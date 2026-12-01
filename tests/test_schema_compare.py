from migval.compare.naming import NameMatcher, to_snake
from migval.compare.schema import compare_schema, norm_default
from migval.config import Checks, Mapping
from migval.findings import Result, Severity


def run(src, tgt, **mapping):
    r = Result("s", "t")
    compare_schema(src, tgt, Mapping(**mapping), Checks(), r)
    return r


def rules(r, sev=None):
    return {(f.rule, f.object) for f in r.findings if sev is None or f.severity == sev}


def test_core_banking_schema_defects(sqlserver_src, aurora_tgt):
    r = run(sqlserver_src, aurora_tgt, schemas={"dbo": "core"}, snake_case=True)
    errors = rules(r, Severity.ERROR)
    assert ("MV-TBL-MISSING", "dbo.AuditTrail") in errors
    assert ("MV-TYPE-SCALE", "dbo.Accounts.Balance") in errors
    assert ("MV-FK-MISSING", "dbo.Transactions") in errors
    warnings = rules(r, Severity.WARNING)
    assert (
        "MV-TYPE-PRECISION",
        "dbo.Transactions.Amount",
    ) in warnings  # money -> float (error under banking)
    assert ("MV-TYPE-TZ", "dbo.Transactions.BookingTs") in warnings
    assert ("MV-NULL-RELAXED", "dbo.Accounts.Status") in warnings
    assert ("MV-IDENTITY-LOST", "dbo.Transactions.TxnId") in warnings
    assert ("MV-CHECK-MISSING", "dbo.Accounts") in warnings
    assert ("MV-IDX-MISSING", "dbo.Transactions") in warnings
    assert ("MV-COLLATION-CI", "*") in warnings
    assert ("MV-CODE-MISSING", "dbo.trg_Transactions_Audit") in warnings
    assert ("MV-CODE-MISSING", "dbo.usp_EndOfDay") in warnings
    infos = rules(r, Severity.INFO)
    assert ("MV-TBL-EXTRA", "core.flyway_schema_history") in infos
    assert ("MV-CODE-NOEQUIV", "dbo.Ledger") in infos
    # what was migrated correctly stays quiet
    assert not any(f.object.startswith("dbo.GLEntries") and f.severity != Severity.INFO for f in r.findings)
    assert not any(f.object == "dbo.Accounts.AvailableBalance" for f in r.findings)
    assert not any(f.rule == "MV-DEFAULT-MISSING" for f in r.findings)


def test_without_snake_case_nothing_matches(sqlserver_src, aurora_tgt):
    r = run(sqlserver_src, aurora_tgt, schemas={"dbo": "core"})
    missing = {f.object for f in r.findings if f.rule == "MV-TBL-MISSING"}
    assert {"dbo.GLEntries", "dbo.AuditTrail"} <= missing


def test_oracle_loans(oracle_src, alloydb_tgt):
    r = run(oracle_src, alloydb_tgt)
    got = rules(r)
    assert ("MV-TYPE-TIME-DROPPED", "LOANS.LOAN_ACCOUNTS.DISBURSED_ON") in got
    assert ("MV-TYPE-UNBOUNDED", "LOANS.LOAN_ACCOUNTS.REVIEW_SEQ") in got
    assert ("MV-IDX-MISSING", "LOANS.LOAN_ACCOUNTS") in got
    assert ("MV-CODE-NOEQUIV", "LOANS.LOAN_PKG") in got
    assert ("MV-CODE-MISSING", "LOANS.PROC_RECALC_SCHEDULE") in got
    assert not any(f.object.startswith("LOANS.INTEREST_ACCRUALS.ACCRUED_AMT") for f in r.findings)
    assert r.counts()["error"] == 0 and r.passed()


def test_identical_snapshots_are_clean(sqlserver_src):
    r = run(sqlserver_src, sqlserver_src)
    assert [f for f in r.findings if f.severity != Severity.INFO] == []
    assert r.score() == 100


def test_auto_schema_mapping(oracle_src, alloydb_tgt):
    for t in alloydb_tgt.tables:
        t.schema = "app"
    r = run(oracle_src, alloydb_tgt)
    assert ("MV-SCHEMA-AUTOMAP", "*") in rules(r)
    assert not any(f.rule == "MV-TBL-MISSING" for f in r.findings)


def test_warehouse_target_downgrades_constraints(sqlserver_src, aurora_tgt):
    aurora_tgt.engine, aurora_tgt.service = "redshift", "redshift"
    r = run(sqlserver_src, aurora_tgt, schemas={"dbo": "core"}, snake_case=True)
    fk = [f for f in r.findings if f.rule == "MV-FK-MISSING"]
    assert fk and all(f.severity == Severity.INFO for f in fk)
    assert not any(f.rule in ("MV-UQ-MISSING", "MV-IDX-MISSING") for f in r.findings)


def test_explicit_table_mapping(sqlserver_src, aurora_tgt):
    r = run(
        sqlserver_src,
        aurora_tgt,
        schemas={"dbo": "core"},
        snake_case=True,
        tables={"dbo.AuditTrail": "core.flyway_schema_history"},
    )
    assert ("MV-TBL-MISSING", "dbo.AuditTrail") not in rules(r)


def test_to_snake():
    assert to_snake("OrderDate") == "order_date"
    assert to_snake("CustomerID") == "customer_id"
    assert to_snake("HTTPStatusCode") == "http_status_code"
    assert to_snake("GLEntries") == "gl_entries"
    assert to_snake("CVV2") == "cvv2"
    assert to_snake("already_snake") == "already_snake"
    m = NameMatcher(Mapping(snake_case=True))
    assert m.key("UX_Accounts_Number") == m.key("ux_accounts_number")


def test_norm_default():
    assert norm_default("((1))") == norm_default("true") == "1"
    assert norm_default("(getdate())") == norm_default("now()") == norm_default("SYSDATE") == "<now>"
    assert norm_default("(newid())") == norm_default("gen_random_uuid()") == "<uuid>"
    assert norm_default("(N'NEW')") == norm_default("'NEW'::character varying") == "new"
    assert norm_default("('P')") == norm_default("'P'::bpchar") == "p"
    assert norm_default("((0.00))") == norm_default("0") == "0"
    assert norm_default("NULL") is None
