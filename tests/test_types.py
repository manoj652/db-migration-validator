import pytest

from migval.findings import Severity
from migval.models import Column
from migval.types import compare_types, normalize, suggest_type


def col(t, length=None, precision=None, scale=None):
    return Column(name="c", data_type=t, length=length, precision=precision, scale=scale)


def verdict(se, st, te, tt, source_engine=""):
    return compare_types(normalize(se, st), normalize(te, tt), te, source_engine or se)


@pytest.mark.parametrize(
    ("src", "tgt", "sev", "rule"),
    [
        # SQL Server -> PostgreSQL
        (col("int"), col("integer"), None, "MV-TYPE-OK"),
        (col("bigint"), col("integer"), Severity.ERROR, "MV-TYPE-NARROW"),
        (col("tinyint"), col("smallint"), None, "MV-TYPE-OK"),
        (col("nvarchar", 320), col("character varying", 255), Severity.ERROR, "MV-TYPE-LENGTH"),
        (col("nvarchar", -1), col("text"), None, "MV-TYPE-OK"),
        (col("nvarchar", -1), col("character varying", 4000), Severity.ERROR, "MV-TYPE-LENGTH"),
        (col("money"), col("numeric", precision=19, scale=4), None, "MV-TYPE-OK"),
        (col("money"), col("numeric", precision=12, scale=2), Severity.ERROR, "MV-TYPE-SCALE"),
        (
            col("decimal", precision=18, scale=2),
            col("numeric", precision=10, scale=2),
            Severity.ERROR,
            "MV-TYPE-NARROW",
        ),
        (col("datetime"), col("date"), Severity.ERROR, "MV-TYPE-TIME-DROPPED"),
        (col("datetime2", scale=7), col("timestamp", scale=6), Severity.WARNING, "MV-TYPE-FRACTIONAL"),
        (col("datetimeoffset", scale=7), col("timestamp", scale=6), Severity.WARNING, "MV-TYPE-TZ"),
        (col("bit"), col("boolean"), None, "MV-TYPE-OK"),
        (col("uniqueidentifier"), col("uuid"), None, "MV-TYPE-OK"),
        (col("uniqueidentifier"), col("character varying", 36), Severity.INFO, "MV-TYPE-SEMANTIC"),
        (col("uniqueidentifier"), col("character varying", 32), Severity.ERROR, "MV-TYPE-LENGTH"),
        (
            col("decimal", precision=8, scale=3),
            col("double precision"),
            Severity.WARNING,
            "MV-TYPE-PRECISION",
        ),
        (col("char", 10), col("character varying", 10), Severity.INFO, "MV-TYPE-PADDING"),
        (col("xml"), col("xml"), None, "MV-TYPE-OK"),
        (col("date"), col("integer"), Severity.ERROR, "MV-TYPE-MISMATCH"),
    ],
)
def test_sqlserver_to_postgres(src, tgt, sev, rule):
    v = compare_types(normalize("sqlserver", src), normalize("postgres", tgt), "postgres", "sqlserver")
    assert (v.severity, v.rule) == (sev, rule)


@pytest.mark.parametrize(
    ("src", "tgt", "sev", "rule"),
    [
        (col("NUMBER", precision=4, scale=0), col("smallint"), None, "MV-TYPE-OK"),
        (col("NUMBER", precision=9, scale=0), col("integer"), None, "MV-TYPE-OK"),
        (col("NUMBER", precision=10, scale=0), col("integer"), Severity.WARNING, "MV-TYPE-RANGE"),
        (col("NUMBER", precision=12, scale=0), col("integer"), Severity.ERROR, "MV-TYPE-NARROW"),
        (col("NUMBER", precision=8, scale=2), col("integer"), Severity.ERROR, "MV-TYPE-SCALE"),
        (col("NUMBER"), col("bigint"), Severity.WARNING, "MV-TYPE-UNBOUNDED"),
        (col("NUMBER"), col("numeric"), None, "MV-TYPE-OK"),
        (col("DATE"), col("timestamp", scale=0), None, "MV-TYPE-OK"),
        (col("DATE"), col("date"), Severity.WARNING, "MV-TYPE-TIME-DROPPED"),
        (col("VARCHAR2", 4000), col("text"), None, "MV-TYPE-OK"),
        (col("NVARCHAR2", 100), col("character varying", 100), None, "MV-TYPE-OK"),
        (col("CLOB"), col("text"), None, "MV-TYPE-OK"),
        (col("BLOB"), col("bytea"), None, "MV-TYPE-OK"),
        (
            col("TIMESTAMP WITH TIME ZONE", scale=6),
            col("timestamp with time zone", scale=6),
            None,
            "MV-TYPE-OK",
        ),
        (col("RAW", 16), col("uuid"), Severity.INFO, "MV-TYPE-SEMANTIC"),
        (col("BINARY_DOUBLE"), col("real"), Severity.WARNING, "MV-TYPE-PRECISION"),
    ],
)
def test_oracle_to_postgres(src, tgt, sev, rule):
    v = compare_types(normalize("oracle", src), normalize("postgres", tgt), "postgres", "oracle")
    assert (v.severity, v.rule) == (sev, rule)


def test_warehouse_and_mysql_targets():
    assert verdict("sqlserver", col("int"), "bigquery", col("INT64")).severity is None
    assert verdict("sqlserver", col("nvarchar", 50), "bigquery", col("STRING")).severity is None
    assert (
        verdict("oracle", col("NUMBER", precision=38, scale=9), "bigquery", col("NUMERIC")).severity is None
    )
    assert (
        verdict("oracle", col("NUMBER", precision=38, scale=12), "bigquery", col("NUMERIC")).rule
        == "MV-TYPE-SCALE"
    )
    assert (
        verdict("sqlserver", col("datetimeoffset", scale=7), "bigquery", col("TIMESTAMP")).rule
        == "MV-TYPE-FRACTIONAL"
    )
    assert verdict("sqlserver", col("bit"), "mysql", col("tinyint")).severity == Severity.INFO
    assert verdict("sqlserver", col("int"), "mysql", col("int unsigned")).severity is None
    assert verdict("oracle", col("VARCHAR2", 100), "sqlserver", col("varchar", 100)).rule == "MV-TYPE-OK"
    assert (
        verdict("sqlserver", col("nvarchar", 100), "redshift", col("character varying", 100)).severity is None
    )


@pytest.mark.parametrize(
    ("engine", "src", "expected"),
    [
        ("postgres", ("sqlserver", col("money")), "numeric(19,4)"),
        ("postgres", ("oracle", col("NUMBER", precision=6, scale=0)), "integer"),
        ("postgres", ("oracle", col("NUMBER")), "numeric"),
        ("postgres", ("sqlserver", col("datetimeoffset", scale=7)), "timestamptz(6)"),
        ("mysql", ("sqlserver", col("nvarchar", 50)), "varchar(50)"),
        ("bigquery", ("sqlserver", col("datetime2", scale=7)), "DATETIME"),
        ("sqlserver", ("oracle", col("NVARCHAR2", 40)), "nvarchar(40)"),
        ("redshift", ("sqlserver", col("nvarchar", 100)), "varchar(400)"),
    ],
)
def test_suggest_type(engine, src, expected):
    assert suggest_type(normalize(*src), engine) == expected
