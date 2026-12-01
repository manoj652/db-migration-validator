from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from conftest import SqliteConnector

from migval.compare.data import DataComparator
from migval.compare.naming import NameMatcher
from migval.compare.values import equal, norm
from migval.config import Checks, Mapping
from migval.findings import Result, TableStat


def test_end_to_end_row_counts_profile_and_sampling(sqlite_pair):
    src_path, tgt_path = sqlite_pair
    with SqliteConnector(src_path) as s, SqliteConnector(tgt_path) as t:
        src, tgt = s.snapshot(), t.snapshot()
    assert src.tables[0].primary_key == ["order_id"]

    result = Result("src", "tgt", tables=[TableStat("main.orders", "main.orders", "matched")])
    checks = Checks(column_profile=True, sample_rows=10, parallelism=2)
    DataComparator(
        src,
        tgt,
        NameMatcher(Mapping()),
        checks,
        lambda: SqliteConnector(src_path),
        lambda: SqliteConnector(tgt_path),
    ).run([(src.tables[0], tgt.tables[0])], result)

    by_rule = {f.rule: f for f in result.findings}
    assert by_rule["MV-ROWCOUNT"].source == 5 and by_rule["MV-ROWCOUNT"].target == 4
    assert "MV-PROFILE-SUM" in by_rule and "MV-PROFILE-MAX" in by_rule
    assert "1 of 5" in by_rule["MV-SAMPLE-MISSING"].message
    diff = by_rule["MV-SAMPLE-DIFF"]
    assert diff.object == "main.orders.amount" and diff.source[0]["key"] == ["2"]
    assert result.tables[0].rows_source == 5 and result.tables[0].rows_target == 4


def test_row_count_tolerance(sqlite_pair):
    src_path, tgt_path = sqlite_pair
    with SqliteConnector(src_path) as s, SqliteConnector(tgt_path) as t:
        src, tgt = s.snapshot(), t.snapshot()
    result = Result("s", "t")
    DataComparator(
        src,
        tgt,
        NameMatcher(Mapping()),
        Checks(row_count_tolerance_pct=25),
        lambda: SqliteConnector(src_path),
        lambda: SqliteConnector(tgt_path),
    ).run([(src.tables[0], tgt.tables[0])], result)
    assert not any(f.rule == "MV-ROWCOUNT" for f in result.findings)


def test_sqlserver_datetimeoffset_decoder():
    import struct

    from migval.connectors.sqlserver import decode_datetimeoffset

    raw = struct.pack("<6hI2h", 2026, 11, 1, 9, 1, 0, 123456700, 5, 30)
    v = decode_datetimeoffset(raw)
    assert v == datetime(2026, 11, 1, 3, 31, 0, 123456, tzinfo=timezone.utc)
    assert v.utcoffset() == timedelta(hours=5, minutes=30)
    assert decode_datetimeoffset(None) is None


def test_failing_stage_keeps_row_counts(sqlite_pair):
    src_path, tgt_path = sqlite_pair

    class Broken(SqliteConnector):
        def column_profile(self, *a, **k):
            raise RuntimeError("ODBC SQL type -155 is not yet supported")

    with SqliteConnector(src_path) as s, SqliteConnector(tgt_path) as t:
        src, tgt = s.snapshot(), t.snapshot()
    result = Result("s", "t", tables=[TableStat("main.orders", "main.orders", "matched")])
    DataComparator(
        src,
        tgt,
        NameMatcher(Mapping()),
        Checks(column_profile=True, sample_rows=10),
        lambda: Broken(src_path),
        lambda: SqliteConnector(tgt_path),
    ).run([(src.tables[0], tgt.tables[0])], result)
    rules = {f.rule for f in result.findings}
    assert {"MV-ROWCOUNT", "MV-DATA-ERROR", "MV-SAMPLE-DIFF"} <= rules
    assert result.tables[0].rows_source == 5


def test_value_equality_across_drivers():
    assert equal(Decimal("10.500"), 10.5)
    assert equal(Decimal("3"), 3)
    assert equal(True, 1)
    assert equal("ABC  ", "ABC")  # CHAR padding
    assert equal("6F9619FF-8B86-D011-B42D-00C04FC964FF", UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff"))
    assert equal(
        datetime(2026, 1, 1, 10, 0, 0, 3000), datetime(2026, 1, 1, 10, 0, 0, 3330)
    )  # DATETIME rounding
    assert not equal(datetime(2026, 1, 1, 10, 0, 0), datetime(2026, 1, 1, 10, 0, 1))
    assert equal(
        datetime(2026, 1, 1, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        datetime(2026, 1, 1, 10, 0),
    )
    assert equal(datetime(2026, 1, 1), date(2026, 1, 1))
    assert not equal(datetime(2026, 1, 1, 9), date(2026, 1, 1))
    assert equal(1.0000001, 1.0, float_tol=1e-6)
    assert equal("", None, empty_is_null=True) and not equal("", None)
    assert equal(memoryview(b"\x01\x02"), b"\x01\x02")
    assert norm(Decimal("1.2300")) == Decimal("1.23")
