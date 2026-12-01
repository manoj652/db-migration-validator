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


def test_sqlserver_to_aurora_finds_every_planted_defect(sqlserver_src, aurora_tgt):
    r = run(sqlserver_src, aurora_tgt, schemas={"dbo": "public"}, snake_case=True)
    errors = rules(r, Severity.ERROR)
    assert ("MV-TBL-MISSING", "dbo.AuditLog") in errors
    assert ("MV-TYPE-LENGTH", "dbo.Customers.Email") in errors
    assert ("MV-TYPE-TIME-DROPPED", "dbo.Orders.OrderDate") in errors
    assert ("MV-TYPE-SCALE", "dbo.Orders.OrderTotal") in errors
    assert ("MV-FK-MISSING", "dbo.Orders") in errors
    assert ("MV-UQ-MISSING", "dbo.Products") in errors
    warnings = rules(r, Severity.WARNING)
    assert ("MV-NULL-RELAXED", "dbo.Orders.Status") in warnings
    assert ("MV-IDENTITY-LOST", "dbo.Shippers.ShipperID") in warnings
    assert ("MV-IDX-MISSING", "dbo.Orders") in warnings
    assert ("MV-COL-EXTRA-NOTNULL", "public.order_lines.loaded_by") in warnings
    assert ("MV-CHECK-MISSING", "dbo.Employees") in warnings
    assert ("MV-COLLATION-CI", "*") in warnings
    assert ("MV-TYPE-PRECISION", "dbo.Products.WeightKg") in warnings
    assert ("MV-CODE-MISSING", "dbo.trg_Orders_Audit") in warnings
    assert ("MV-CODE-MISSING", "dbo.vw_SalesByMonth") in warnings
    infos = rules(r, Severity.INFO)
    assert ("MV-TBL-EXTRA", "public.flyway_schema_history") in infos
    assert ("MV-CODE-NOEQUIV", "dbo.Clients") in infos
    # Things that are fine must stay quiet
    assert not any(f.object == "dbo.OrderLines.UnitPrice" for f in r.findings)
    assert not any(f.rule == "MV-DEFAULT-MISSING" for f in r.findings)
    assert not r.passed()


def test_without_snake_case_nothing_matches(sqlserver_src, aurora_tgt):
    r = run(sqlserver_src, aurora_tgt, schemas={"dbo": "public"})
    missing = [f for f in r.findings if f.rule == "MV-TBL-MISSING"]
    assert {f.object for f in missing} >= {"dbo.OrderLines", "dbo.AuditLog"}


def test_oracle_to_alloydb(oracle_src, alloydb_tgt):
    r = run(oracle_src, alloydb_tgt)
    got = rules(r)
    assert ("MV-SCHEMA-AUTOMAP", "*") not in got  # HR vs hr already match case-insensitively
    assert ("MV-TYPE-TIME-DROPPED", "HR.EMPLOYEES.HIRE_DATE") in got
    assert ("MV-TYPE-UNBOUNDED", "HR.EMPLOYEES.BONUS") in got
    assert ("MV-CHECK-MISSING", "HR.JOB_HISTORY") in got
    assert ("MV-CODE-NOEQUIV", "HR.EMP_PKG") in got
    assert ("MV-CODE-MISSING", "HR.UPDATE_JOB_HISTORY") in got
    # procedure converted to a function is accepted
    assert ("MV-CODE-MISSING", "HR.SECURE_DML") not in got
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
    r = run(sqlserver_src, aurora_tgt, schemas={"dbo": "public"}, snake_case=True)
    fk = [f for f in r.findings if f.rule == "MV-FK-MISSING"]
    assert fk and all(f.severity == Severity.INFO for f in fk)
    assert not any(f.rule in ("MV-UQ-MISSING", "MV-IDX-MISSING") for f in r.findings)


def test_explicit_table_and_column_mapping(sqlserver_src, aurora_tgt):
    r = run(
        sqlserver_src,
        aurora_tgt,
        schemas={"dbo": "public"},
        snake_case=True,
        tables={"dbo.AuditLog": "public.flyway_schema_history"},
    )
    assert ("MV-TBL-MISSING", "dbo.AuditLog") not in rules(r)


def test_to_snake():
    assert to_snake("OrderDate") == "order_date"
    assert to_snake("CustomerID") == "customer_id"
    assert to_snake("HTTPStatusCode") == "http_status_code"
    assert to_snake("LineNo") == "line_no"
    assert to_snake("already_snake") == "already_snake"
    m = NameMatcher(Mapping(snake_case=True))
    assert m.key("UX_Products_Sku") == m.key("ux_products_sku")


def test_norm_default():
    assert norm_default("((1))") == norm_default("true") == "1"
    assert norm_default("(getdate())") == norm_default("now()") == norm_default("SYSDATE") == "<now>"
    assert norm_default("(newid())") == norm_default("gen_random_uuid()") == "<uuid>"
    assert norm_default("(N'NEW')") == norm_default("'NEW'::character varying") == "new"
    assert norm_default("((0.00))") == norm_default("0") == "0"
    assert norm_default("NULL") is None
