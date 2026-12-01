"""Cross-dialect type normalisation and compatibility rules.

Each engine's raw column type is turned into a :class:`Canon` (family + size).
:func:`compare_types` then decides whether the target type can hold every value
of the source type, and how bad it is when it cannot.
"""

from __future__ import annotations

from dataclasses import dataclass

from .findings import Severity
from .models import Column

UNBOUNDED = None


@dataclass(frozen=True)
class Canon:
    family: (
        str  # int decimal float bool string binary date time timestamp uuid json xml interval spatial other
    )
    raw: str
    bits: int | None = None  # int / float width
    precision: int | None = None  # decimal precision, or fractional-second digits for time/timestamp
    scale: int | None = None
    length: int | None = None  # chars / bytes, None = unbounded
    unicode: bool = True
    fixed: bool = False
    tz: bool = False
    unsigned: bool = False

    def describe(self) -> str:
        return self.raw


# Largest number of decimal digits every value of a signed integer type can hold.
INT_SAFE_DIGITS = {8: 2, 16: 4, 24: 6, 32: 9, 64: 18}
# Digits needed to hold every value of a signed integer type.
INT_FULL_DIGITS = {8: 3, 16: 5, 24: 8, 32: 10, 64: 19}


def _fmt(col: Column) -> str:
    t = col.data_type
    if col.precision is not None and t.lower() in {"decimal", "numeric", "number"}:
        return f"{t}({col.precision},{col.scale or 0})"
    if col.length is not None:
        return f"{t}({'max' if col.length == -1 else col.length})"
    return t


def _len(col: Column) -> int | None:
    return None if col.length in (None, -1) or (col.length or 0) <= 0 else col.length


def normalize(engine: str, col: Column) -> Canon:
    fn = _NORMALIZERS.get(engine)
    if fn is None:
        raise ValueError(f"No type normaliser for engine '{engine}'")
    return fn(col)


# --------------------------------------------------------------------------- SQL Server
def _sqlserver(col: Column) -> Canon:
    t = col.data_type.lower()
    raw = _fmt(col)
    ints = {"tinyint": 8, "smallint": 16, "int": 32, "bigint": 64}
    if t in ints:
        return Canon("int", raw, bits=ints[t], unsigned=t == "tinyint")
    if t in ("decimal", "numeric"):
        return Canon("decimal", raw, precision=col.precision or 18, scale=col.scale or 0)
    if t == "money":
        return Canon("decimal", raw, precision=19, scale=4)
    if t == "smallmoney":
        return Canon("decimal", raw, precision=10, scale=4)
    if t == "real":
        return Canon("float", raw, bits=32)
    if t == "float":
        return Canon("float", raw, bits=32 if (col.precision or 53) <= 24 else 64)
    if t == "bit":
        return Canon("bool", raw)
    if t in ("char", "varchar", "nchar", "nvarchar"):
        return Canon("string", raw, length=_len(col), unicode=t.startswith("n"), fixed=t in ("char", "nchar"))
    if t in ("text", "ntext"):
        return Canon("string", raw, length=UNBOUNDED, unicode=t == "ntext")
    if t in ("binary", "varbinary"):
        return Canon("binary", raw, length=_len(col), fixed=t == "binary")
    if t == "image":
        return Canon("binary", raw)
    if t in ("timestamp", "rowversion"):
        return Canon("binary", raw, length=8, fixed=True)
    if t == "date":
        return Canon("date", raw)
    if t == "time":
        return Canon("time", raw, precision=col.scale if col.scale is not None else 7)
    if t == "datetime":
        return Canon("timestamp", raw, precision=3)
    if t == "smalldatetime":
        return Canon("timestamp", raw, precision=0)
    if t == "datetime2":
        return Canon("timestamp", raw, precision=col.scale if col.scale is not None else 7)
    if t == "datetimeoffset":
        return Canon("timestamp", raw, precision=col.scale if col.scale is not None else 7, tz=True)
    if t == "uniqueidentifier":
        return Canon("uuid", raw)
    if t == "xml":
        return Canon("xml", raw)
    if t == "json":
        return Canon("json", raw)
    if t in ("geography", "geometry"):
        return Canon("spatial", raw)
    return Canon("other", raw)


# --------------------------------------------------------------------------- Oracle
def _oracle(col: Column) -> Canon:
    t = col.data_type.upper()
    raw = _fmt(col)
    if t in ("NUMBER", "DECIMAL", "NUMERIC"):
        if col.precision is None and col.scale is None:
            return Canon("decimal", raw, precision=None, scale=None)  # unconstrained NUMBER
        if col.precision is None:  # NUMBER(*,s) / INTEGER
            return Canon("decimal", raw, precision=38, scale=col.scale or 0)
        return Canon("decimal", raw, precision=col.precision, scale=col.scale or 0)
    if t in ("INTEGER", "INT", "SMALLINT"):
        return Canon("decimal", raw, precision=38, scale=0)
    if t == "FLOAT":
        return Canon("float", raw, bits=64)
    if t == "BINARY_FLOAT":
        return Canon("float", raw, bits=32)
    if t == "BINARY_DOUBLE":
        return Canon("float", raw, bits=64)
    if t in ("VARCHAR2", "VARCHAR", "NVARCHAR2", "CHAR", "NCHAR"):
        return Canon("string", raw, length=_len(col), unicode=t.startswith("N"), fixed=t in ("CHAR", "NCHAR"))
    if t in ("CLOB", "NCLOB", "LONG"):
        return Canon("string", raw, length=UNBOUNDED, unicode=t == "NCLOB")
    if t in ("BLOB", "LONG RAW", "BFILE"):
        return Canon("binary", raw)
    if t == "RAW":
        if col.length == 16:
            return Canon("binary", raw, length=16, fixed=True)  # often a GUID
        return Canon("binary", raw, length=_len(col))
    if t == "DATE":
        # Oracle DATE always carries a time of day (to the second).
        return Canon("timestamp", raw, precision=0)
    if t.startswith("TIMESTAMP"):
        p = col.scale if col.scale is not None else 6
        return Canon("timestamp", raw, precision=p, tz="TIME ZONE" in t)
    if t.startswith("INTERVAL"):
        return Canon("interval", raw)
    if t in ("XMLTYPE",):
        return Canon("xml", raw)
    if t == "JSON":
        return Canon("json", raw)
    if t == "BOOLEAN":
        return Canon("bool", raw)
    if t in ("SDO_GEOMETRY",):
        return Canon("spatial", raw)
    return Canon("other", raw)


# --------------------------------------------------------------------------- PostgreSQL / Redshift
def _postgres(col: Column) -> Canon:
    t = col.data_type.lower()
    raw = _fmt(col)
    ints = {"smallint": 16, "int2": 16, "integer": 32, "int": 32, "int4": 32, "bigint": 64, "int8": 64}
    if t in ints:
        return Canon("int", raw, bits=ints[t])
    if t in ("numeric", "decimal"):
        if col.precision is None:
            return Canon("decimal", raw, precision=None, scale=None)
        return Canon("decimal", raw, precision=col.precision, scale=col.scale or 0)
    if t == "money":
        return Canon("decimal", raw, precision=19, scale=2)
    if t in ("real", "float4"):
        return Canon("float", raw, bits=32)
    if t in ("double precision", "float8", "float"):
        return Canon("float", raw, bits=64)
    if t in ("boolean", "bool"):
        return Canon("bool", raw)
    if t in ("character", "char", "bpchar", "nchar"):
        return Canon("string", raw, length=_len(col) or 1, fixed=True)
    if t in ("character varying", "varchar", "nvarchar"):
        return Canon("string", raw, length=_len(col))
    if t in ("text", "citext", "name"):
        return Canon("string", raw, length=UNBOUNDED)
    if t in ("bytea", "varbyte", "binary varying"):
        return Canon("binary", raw, length=_len(col))
    if t == "date":
        return Canon("date", raw)
    if t in ("time", "time without time zone"):
        return Canon("time", raw, precision=col.scale if col.scale is not None else 6)
    if t in ("timetz", "time with time zone"):
        return Canon("time", raw, precision=col.scale if col.scale is not None else 6, tz=True)
    if t in ("timestamp", "timestamp without time zone"):
        return Canon("timestamp", raw, precision=col.scale if col.scale is not None else 6)
    if t in ("timestamptz", "timestamp with time zone"):
        return Canon("timestamp", raw, precision=col.scale if col.scale is not None else 6, tz=True)
    if t == "uuid":
        return Canon("uuid", raw)
    if t in ("json", "jsonb", "super"):
        return Canon("json", raw)
    if t == "xml":
        return Canon("xml", raw)
    if t == "interval":
        return Canon("interval", raw)
    if t in ("geometry", "geography"):
        return Canon("spatial", raw)
    return Canon("other", raw)


# --------------------------------------------------------------------------- MySQL / MariaDB
def _mysql(col: Column) -> Canon:
    t = col.data_type.lower()
    raw = _fmt(col)
    unsigned = "unsigned" in t
    base = t.replace(" unsigned", "").strip()
    ints = {"tinyint": 8, "smallint": 16, "mediumint": 24, "int": 32, "integer": 32, "bigint": 64}
    if base in ints:
        bits = ints[base]
        return Canon(
            "int", raw, bits=min(64, bits * 2) if unsigned and bits < 64 else bits, unsigned=unsigned
        )
    if base in ("decimal", "numeric"):
        return Canon("decimal", raw, precision=col.precision or 10, scale=col.scale or 0)
    if base == "float":
        return Canon("float", raw, bits=32)
    if base in ("double", "real"):
        return Canon("float", raw, bits=64)
    if base in ("bool", "boolean"):
        return Canon("bool", raw)
    if base == "bit":
        return Canon("bool", raw) if (col.precision or 1) == 1 else Canon("binary", raw, length=8)
    if base in ("char", "varchar"):
        return Canon("string", raw, length=_len(col), fixed=base == "char")
    if base in ("tinytext", "text", "mediumtext", "longtext"):
        caps = {"tinytext": 255, "text": 65535, "mediumtext": 16777215, "longtext": None}
        return Canon("string", raw, length=caps[base])
    if base in ("enum", "set"):
        return Canon("string", raw, length=_len(col))
    if base in ("binary", "varbinary"):
        return Canon("binary", raw, length=_len(col), fixed=base == "binary")
    if base in ("tinyblob", "blob", "mediumblob", "longblob"):
        return Canon("binary", raw)
    if base == "date":
        return Canon("date", raw)
    if base == "time":
        return Canon("time", raw, precision=col.scale or 0)
    if base in ("datetime", "timestamp"):
        return Canon("timestamp", raw, precision=col.scale or 0)
    if base == "year":
        return Canon("int", raw, bits=16)
    if base == "json":
        return Canon("json", raw)
    if base in ("geometry", "point", "linestring", "polygon"):
        return Canon("spatial", raw)
    return Canon("other", raw)


# --------------------------------------------------------------------------- BigQuery
def _bigquery(col: Column) -> Canon:
    t = col.data_type.upper()
    raw = _fmt(col)
    if t in ("INT64", "INTEGER", "INT", "BIGINT", "SMALLINT", "TINYINT", "BYTEINT"):
        return Canon("int", raw, bits=64)
    if t in ("NUMERIC", "DECIMAL"):
        return Canon(
            "decimal", raw, precision=col.precision or 38, scale=col.scale if col.scale is not None else 9
        )
    if t in ("BIGNUMERIC", "BIGDECIMAL"):
        return Canon(
            "decimal", raw, precision=col.precision or 76, scale=col.scale if col.scale is not None else 38
        )
    if t in ("FLOAT64", "FLOAT"):
        return Canon("float", raw, bits=64)
    if t in ("BOOL", "BOOLEAN"):
        return Canon("bool", raw)
    if t == "STRING":
        return Canon("string", raw, length=_len(col))
    if t == "BYTES":
        return Canon("binary", raw, length=_len(col))
    if t == "DATE":
        return Canon("date", raw)
    if t == "TIME":
        return Canon("time", raw, precision=6)
    if t == "DATETIME":
        return Canon("timestamp", raw, precision=6)
    if t == "TIMESTAMP":
        return Canon("timestamp", raw, precision=6, tz=True)
    if t == "JSON":
        return Canon("json", raw)
    if t == "GEOGRAPHY":
        return Canon("spatial", raw)
    if t == "INTERVAL":
        return Canon("interval", raw)
    return Canon("other", raw)


_NORMALIZERS = {
    "sqlserver": _sqlserver,
    "oracle": _oracle,
    "postgres": _postgres,
    "redshift": _postgres,
    "mysql": _mysql,
    "bigquery": _bigquery,
}


# --------------------------------------------------------------------------- compatibility
@dataclass
class TypeVerdict:
    severity: Severity | None  # None = fully compatible, no finding
    rule: str
    message: str
    recommendation: str | None = None


def _ok() -> TypeVerdict:
    return TypeVerdict(None, "MV-TYPE-OK", "compatible")


def _int_digits(c: Canon) -> int | None:
    if c.family == "int":
        return INT_FULL_DIGITS.get(c.bits or 64, 19)
    if c.family == "decimal":
        if c.precision is None:
            return None
        return c.precision - (c.scale or 0)
    return None


def compare_types(src: Canon, tgt: Canon, target_engine: str, source_engine: str = "") -> TypeVerdict:
    sf, tf = src.family, tgt.family
    suggest = suggest_type(src, target_engine)
    rec = f"Use {suggest} on the target." if suggest else None

    # ---------------------------------------------------------------- same family
    if sf == tf:
        if sf == "int":
            if (tgt.bits or 64) >= (src.bits or 64):
                return _ok()
            if src.unsigned and src.bits == 8 and (tgt.bits or 0) >= 16:
                return _ok()
            return TypeVerdict(
                Severity.ERROR,
                "MV-TYPE-NARROW",
                f"Integer narrowed from {src.bits}-bit to {tgt.bits}-bit: values can overflow",
                rec,
            )
        if sf == "decimal":
            return _decimal_vs_decimal(src, tgt, rec)
        if sf == "float":
            if (tgt.bits or 64) >= (src.bits or 64):
                return _ok()
            return TypeVerdict(
                Severity.WARNING,
                "MV-TYPE-PRECISION",
                f"Float narrowed from {src.bits}-bit to {tgt.bits}-bit: precision loss",
                rec,
            )
        if sf in ("string", "binary"):
            return _sized(src, tgt, rec)
        if sf in ("timestamp", "time"):
            if src.tz and not tgt.tz:
                return TypeVerdict(
                    Severity.WARNING, "MV-TYPE-TZ", "Time-zone offset is dropped by the target type", rec
                )
            if (tgt.precision if tgt.precision is not None else 6) < (src.precision or 0):
                return TypeVerdict(
                    Severity.WARNING,
                    "MV-TYPE-FRACTIONAL",
                    f"Fractional seconds cut from {src.precision} to {tgt.precision} digits",
                    rec,
                )
            if tgt.tz and not src.tz:
                return TypeVerdict(
                    Severity.INFO,
                    "MV-TYPE-TZ-ADDED",
                    "Target stores a time zone the source did not; check the session time zone used by the load",
                    None,
                )
            return _ok()
        return _ok()

    # ---------------------------------------------------------------- cross family
    pair = (sf, tf)
    if pair == ("int", "decimal"):
        need, have = INT_FULL_DIGITS.get(src.bits or 64, 19), _int_digits(tgt)
        if have is None or have >= need:
            return _ok()
        return TypeVerdict(
            Severity.ERROR,
            "MV-TYPE-NARROW",
            f"{src.raw} needs {need} integer digits; {tgt.raw} holds {have}",
            rec,
        )
    if pair == ("decimal", "int"):
        if src.scale and src.scale > 0:
            return TypeVerdict(
                Severity.ERROR,
                "MV-TYPE-SCALE",
                f"{src.raw} has {src.scale} decimal places; {tgt.raw} drops them",
                rec,
            )
        if src.precision is None:
            return TypeVerdict(
                Severity.WARNING,
                "MV-TYPE-UNBOUNDED",
                f"Unconstrained {src.raw} mapped to {tgt.raw}: confirm every value is a whole number in range",
                "Profile the column (max/min, fractional part) or use numeric on the target.",
            )
        safe = INT_SAFE_DIGITS.get(tgt.bits or 64, 18)
        if src.precision <= safe:
            return _ok()
        full = INT_FULL_DIGITS.get(tgt.bits or 64, 19)
        if src.precision <= full:
            return TypeVerdict(
                Severity.WARNING,
                "MV-TYPE-RANGE",
                f"{src.raw} can exceed the range of {tgt.raw} at the top of its precision",
                rec,
            )
        return TypeVerdict(
            Severity.ERROR,
            "MV-TYPE-NARROW",
            f"{src.raw} holds up to {src.precision} digits; {tgt.raw} overflows",
            rec,
        )
    if sf in ("int", "decimal") and tf == "float":
        return TypeVerdict(
            Severity.WARNING, "MV-TYPE-PRECISION", f"Exact {src.raw} stored as approximate {tgt.raw}", rec
        )
    if sf == "float" and tf == "decimal":
        return TypeVerdict(
            Severity.WARNING,
            "MV-TYPE-PRECISION",
            f"Approximate {src.raw} stored as exact {tgt.raw}: rounding and range differ",
            rec,
        )
    if pair in (("bool", "int"), ("int", "bool")):
        if sf == "int" and (src.bits or 64) > 8:
            return TypeVerdict(Severity.ERROR, "MV-TYPE-MISMATCH", f"{src.raw} cannot fit a boolean", rec)
        return TypeVerdict(
            Severity.INFO, "MV-TYPE-SEMANTIC", f"{src.raw} stored as {tgt.raw} (0/1 semantics)", None
        )
    if pair == ("timestamp", "date"):
        sev = Severity.WARNING if source_engine == "oracle" and src.precision == 0 else Severity.ERROR
        return TypeVerdict(
            sev, "MV-TYPE-TIME-DROPPED", f"{src.raw} carries a time of day; {tgt.raw} drops it", rec
        )
    if pair == ("date", "timestamp"):
        return TypeVerdict(Severity.INFO, "MV-TYPE-SEMANTIC", f"{src.raw} widened to {tgt.raw}", None)
    if pair == ("uuid", "string"):
        if tgt.length is None or tgt.length >= 36:
            return TypeVerdict(Severity.INFO, "MV-TYPE-SEMANTIC", f"{src.raw} stored as text {tgt.raw}", rec)
        return TypeVerdict(
            Severity.ERROR, "MV-TYPE-LENGTH", f"{tgt.raw} is too short for a 36-char GUID", rec
        )
    if pair == ("uuid", "binary"):
        if tgt.length is None or tgt.length >= 16:
            return TypeVerdict(Severity.INFO, "MV-TYPE-SEMANTIC", f"{src.raw} stored as {tgt.raw}", rec)
        return TypeVerdict(Severity.ERROR, "MV-TYPE-LENGTH", f"{tgt.raw} is too short for a GUID", rec)
    if pair in (("binary", "uuid"), ("string", "uuid")):
        return TypeVerdict(
            Severity.INFO,
            "MV-TYPE-SEMANTIC",
            f"{src.raw} converted to {tgt.raw}: every source value must be a valid GUID",
            None,
        )
    if pair in (("json", "string"), ("xml", "string"), ("string", "json"), ("string", "xml")):
        if tf == "string" and tgt.length is not None:
            return TypeVerdict(
                Severity.WARNING,
                "MV-TYPE-LENGTH",
                f"{src.raw} stored in bounded {tgt.raw}: large documents will be cut",
                rec,
            )
        return TypeVerdict(Severity.INFO, "MV-TYPE-SEMANTIC", f"{src.raw} stored as {tgt.raw}", None)
    if sf == "interval" and tf in ("string", "int", "decimal"):
        return TypeVerdict(Severity.WARNING, "MV-TYPE-SEMANTIC", f"{src.raw} flattened to {tgt.raw}", rec)
    if tf == "string" and (tgt.length is None or tgt.length >= 64):
        return TypeVerdict(
            Severity.WARNING,
            "MV-TYPE-LOSSY",
            f"{src.raw} stored as text {tgt.raw}: type checks and ordering are lost",
            rec,
        )
    if sf == "spatial" and tf in ("binary", "string"):
        return TypeVerdict(Severity.WARNING, "MV-TYPE-LOSSY", f"Spatial {src.raw} stored as {tgt.raw}", rec)

    return TypeVerdict(Severity.ERROR, "MV-TYPE-MISMATCH", f"{src.raw} is not compatible with {tgt.raw}", rec)


def _decimal_vs_decimal(src: Canon, tgt: Canon, rec: str | None) -> TypeVerdict:
    if tgt.precision is None:
        return _ok()
    if src.precision is None:
        return TypeVerdict(
            Severity.WARNING,
            "MV-TYPE-UNBOUNDED",
            f"Unconstrained {src.raw} mapped to bounded {tgt.raw}: profile the data",
            "Profile max integer digits and scale, or use unconstrained numeric on the target.",
        )
    if (tgt.scale or 0) < (src.scale or 0):
        return TypeVerdict(
            Severity.ERROR,
            "MV-TYPE-SCALE",
            f"Scale cut from {src.scale} to {tgt.scale}: values get rounded",
            rec,
        )
    if (tgt.precision - (tgt.scale or 0)) < (src.precision - (src.scale or 0)):
        return TypeVerdict(
            Severity.ERROR,
            "MV-TYPE-NARROW",
            f"Integer digits cut from {src.precision - (src.scale or 0)} to "
            f"{tgt.precision - (tgt.scale or 0)}: large values overflow",
            rec,
        )
    return _ok()


def _sized(src: Canon, tgt: Canon, rec: str | None) -> TypeVerdict:
    if src.length is None and tgt.length is not None:
        return TypeVerdict(
            Severity.ERROR,
            "MV-TYPE-LENGTH",
            f"Unbounded {src.raw} mapped to {tgt.raw}: long values will be truncated or rejected",
            rec,
        )
    if src.length is not None and tgt.length is not None and tgt.length < src.length:
        return TypeVerdict(
            Severity.ERROR, "MV-TYPE-LENGTH", f"Length cut from {src.length} to {tgt.length}", rec
        )
    if src.family == "string" and src.unicode and not tgt.unicode:
        return TypeVerdict(
            Severity.WARNING,
            "MV-TYPE-UNICODE",
            f"Unicode {src.raw} stored in non-Unicode {tgt.raw}: non-Latin text can be lost",
            rec,
        )
    if src.fixed and not tgt.fixed and src.family == "string":
        return TypeVerdict(
            Severity.INFO,
            "MV-TYPE-PADDING",
            f"Fixed-width {src.raw} became variable {tgt.raw}: trailing-space comparisons may differ",
            None,
        )
    return _ok()


# --------------------------------------------------------------------------- suggestions
def suggest_type(src: Canon, engine: str) -> str | None:
    """A target type that holds every value of ``src`` on ``engine``."""
    f = src.family
    pg_like = engine in ("postgres", "redshift")
    if f == "int":
        bits = src.bits or 64
        if src.unsigned and bits == 8:
            bits = 16
        return {
            "postgres": {8: "smallint", 16: "smallint", 32: "integer", 64: "bigint"},
            "redshift": {8: "smallint", 16: "smallint", 32: "integer", 64: "bigint"},
            "mysql": {8: "tinyint", 16: "smallint", 24: "mediumint", 32: "int", 64: "bigint"},
            "sqlserver": {8: "tinyint", 16: "smallint", 32: "int", 64: "bigint"},
            "oracle": {8: "NUMBER(3)", 16: "NUMBER(5)", 32: "NUMBER(10)", 64: "NUMBER(19)"},
            "bigquery": {8: "INT64", 16: "INT64", 32: "INT64", 64: "INT64"},
        }.get(engine, {}).get(bits)
    if f == "decimal":
        p, s = src.precision, src.scale or 0
        if p is None:
            return {
                "postgres": "numeric",
                "redshift": "numeric(38,10)",
                "mysql": "decimal(65,30)",
                "sqlserver": "decimal(38,10)",
                "oracle": "NUMBER",
                "bigquery": "BIGNUMERIC",
            }.get(engine)
        if engine == "bigquery":
            return "NUMERIC" if p - s <= 29 and s <= 9 else "BIGNUMERIC"
        if s == 0 and engine in ("postgres", "redshift", "mysql", "sqlserver"):
            if p <= 4:
                return "smallint"
            if p <= 9:
                return "integer" if pg_like else "int"
            if p <= 18:
                return "bigint"
        name = (
            "NUMBER" if engine == "oracle" else ("decimal" if engine in ("mysql", "sqlserver") else "numeric")
        )
        return f"{name}({p},{s})"
    if f == "float":
        return {
            "postgres": {32: "real", 64: "double precision"},
            "redshift": {32: "real", 64: "double precision"},
            "mysql": {32: "float", 64: "double"},
            "sqlserver": {32: "real", 64: "float"},
            "oracle": {32: "BINARY_FLOAT", 64: "BINARY_DOUBLE"},
            "bigquery": {32: "FLOAT64", 64: "FLOAT64"},
        }.get(engine, {}).get(src.bits or 64)
    if f == "bool":
        return {
            "postgres": "boolean",
            "redshift": "boolean",
            "mysql": "tinyint(1)",
            "sqlserver": "bit",
            "oracle": "NUMBER(1)",
            "bigquery": "BOOL",
        }.get(engine)
    if f == "string":
        n = src.length
        if engine == "bigquery":
            return "STRING"
        if n is None:
            return {
                "postgres": "text",
                "redshift": "varchar(65535)",
                "mysql": "longtext",
                "sqlserver": "nvarchar(max)",
                "oracle": "CLOB",
            }.get(engine)
        if engine == "sqlserver":
            return f"{'n' if src.unicode else ''}{'char' if src.fixed else 'varchar'}({n})"
        if engine == "oracle":
            return f"{'N' if src.unicode else ''}VARCHAR2({n})"
        if engine == "redshift":
            return f"varchar({min(65535, n * (4 if src.unicode else 1))})"  # Redshift sizes in bytes
        return f"{'char' if src.fixed else 'varchar'}({n})"
    if f == "binary":
        return {
            "postgres": "bytea",
            "redshift": "varbyte",
            "mysql": "longblob",
            "sqlserver": "varbinary(max)",
            "oracle": "BLOB",
            "bigquery": "BYTES",
        }.get(engine)
    if f == "date":
        return {"bigquery": "DATE", "oracle": "DATE"}.get(engine, "date")
    if f == "time":
        p = src.precision if src.precision is not None else 6
        return {
            "postgres": f"time({min(p, 6)})",
            "mysql": f"time({min(p, 6)})",
            "sqlserver": f"time({min(p, 7)})",
            "bigquery": "TIME",
        }.get(engine)
    if f == "timestamp":
        p = src.precision if src.precision is not None else 6
        if engine in ("postgres", "redshift"):
            return f"timestamp{'tz' if src.tz else ''}" + (f"({min(p, 6)})" if engine == "postgres" else "")
        if engine == "mysql":
            return f"datetime({min(p, 6)})"
        if engine == "sqlserver":
            return f"datetimeoffset({min(p, 7)})" if src.tz else f"datetime2({min(p, 7)})"
        if engine == "oracle":
            return f"TIMESTAMP({min(p, 9)})" + (" WITH TIME ZONE" if src.tz else "")
        if engine == "bigquery":
            return "TIMESTAMP" if src.tz else "DATETIME"
    if f == "uuid":
        return {
            "postgres": "uuid",
            "redshift": "char(36)",
            "mysql": "char(36)",
            "sqlserver": "uniqueidentifier",
            "oracle": "RAW(16)",
            "bigquery": "STRING",
        }.get(engine)
    if f == "json":
        return {
            "postgres": "jsonb",
            "redshift": "super",
            "mysql": "json",
            "sqlserver": "nvarchar(max)",
            "oracle": "JSON",
            "bigquery": "JSON",
        }.get(engine)
    if f == "xml":
        return {"postgres": "xml", "sqlserver": "xml", "oracle": "XMLTYPE"}.get(engine)
    return None
