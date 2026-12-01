"""Data validation: exact row counts, column profiles and key-matched row sampling."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from ..config import Checks
from ..connectors.base import Connector
from ..findings import Category, Finding, Result, Severity, TableStat
from ..models import Snapshot, Table
from ..sensitive import mask
from ..types import normalize
from .naming import NameMatcher
from .values import equal, norm_key, show

E, W, I = Severity.ERROR, Severity.WARNING, Severity.INFO
_PROFILE_FAMILIES = {
    "int": "num",
    "decimal": "num",
    "float": "num",
    "date": "time",
    "timestamp": "time",
    "string": "str",
}
_SKIP_SAMPLE = {"binary", "spatial", "xml", "json", "other", "interval"}


class DataComparator:
    def __init__(
        self,
        src: Snapshot,
        tgt: Snapshot,
        names: NameMatcher,
        checks: Checks,
        src_factory: Callable[[], Connector],
        tgt_factory: Callable[[], Connector],
        progress: Callable[[str], None] | None = None,
        sensitive: set[str] | None = None,
        mask_mode: str = "sensitive",
    ):
        self.src, self.tgt, self.names, self.checks = src, tgt, names, checks
        self.sensitive = {s.lower() for s in (sensitive or set())}  # source schema.table.column
        self.mask_mode = mask_mode
        self.src_factory, self.tgt_factory = src_factory, tgt_factory
        self.progress = progress or (lambda _msg: None)
        self._local = threading.local()
        self._opened: list[Connector] = []
        self._lock = threading.Lock()
        self.empty_is_null = src.engine == "oracle" or tgt.engine == "oracle"

    def _show(self, table: Table, column: str, value: Any) -> str:
        """Render a value for a report, masking customer data so reports can be shared."""
        hidden = self.mask_mode == "all" or (
            self.mask_mode == "sensitive" and f"{table.fqn}.{column}".lower() in self.sensitive
        )
        return mask(value) if hidden else show(value)

    def _conns(self) -> tuple[Connector, Connector]:
        if not hasattr(self._local, "pair"):
            pair = (self.src_factory().open(), self.tgt_factory().open())
            self._local.pair = pair
            with self._lock:
                self._opened.extend(pair)
        return self._local.pair

    def run(self, pairs: list[tuple[Table, Table]], result: Result) -> None:
        stats = {s.source: s for s in result.tables}
        try:
            with ThreadPoolExecutor(max_workers=max(1, self.checks.parallelism)) as pool:
                futs = {pool.submit(self._table, s, t): (s, t) for s, t in pairs}
                for fut in as_completed(futs):
                    s, t = futs[fut]
                    try:
                        findings, counts = fut.result()
                    except Exception as e:  # keep going: one bad table must not sink the run
                        findings, counts = (
                            [
                                Finding(
                                    W,
                                    Category.ROW_COUNT,
                                    s.fqn,
                                    f"Data checks failed: {e}",
                                    rule="MV-DATA-ERROR",
                                )
                            ],
                            (None, None),
                        )
                    result.extend(findings)
                    st: TableStat | None = stats.get(s.fqn)
                    if st is not None:
                        st.rows_source, st.rows_target = counts
                        st.errors += sum(1 for f in findings if f.severity == E)
                        st.warnings += sum(1 for f in findings if f.severity == W)
                    self.progress(s.fqn)
        finally:
            for c in self._opened:
                with contextlib.suppress(Exception):
                    c.close()
        result.metadata["row_counts"] = "exact" if self.checks.row_counts else "estimated"

    # ------------------------------------------------------------------ one table
    def _table(self, s: Table, t: Table) -> tuple[list[Finding], tuple[int | None, int | None]]:
        sc, tc = self._conns()
        out: list[Finding] = []
        ns = nt = None
        if self.checks.row_counts:
            ns, nt = sc.row_count(s.schema, s.name), tc.row_count(t.schema, t.name)
            tol = self.checks.row_count_tolerance_pct / 100.0
            diff = abs(ns - nt)
            if diff > tol * max(ns, 1):
                out.append(
                    Finding(
                        E,
                        Category.ROW_COUNT,
                        s.fqn,
                        f"Row count differs by {nt - ns:+,} ({_pct(diff, ns)})",
                        ns,
                        nt,
                        "Re-run the load for this table or check the CDC lag.",
                        "MV-ROWCOUNT",
                    )
                )
        cols, _, _ = self.names.pair_columns(s, t)
        # Each stage fails on its own, so one unsupported type cannot hide the other evidence.
        if self.checks.column_profile and cols:
            out += self._guard("column profile", s, lambda: self._profile(s, t, cols, sc, tc))
        if self.checks.sample_rows > 0:
            out += self._guard("row sampling", s, lambda: self._sample(s, t, cols, sc, tc))
        return out, (ns, nt)

    def _guard(self, stage: str, s: Table, fn: Callable[[], list[Finding]]) -> list[Finding]:
        try:
            return fn()
        except Exception as e:
            return [
                Finding(
                    W, Category.ROW_COUNT, s.fqn, f"{stage.capitalize()} failed: {e}", rule="MV-DATA-ERROR"
                )
            ]

    def _profile(self, s: Table, t: Table, cols: list, sc: Connector, tc: Connector) -> list[Finding]:
        src_cols, tgt_cols = [], []
        for a, b in cols:
            ca, cb = normalize(self.src.engine, a), normalize(self.tgt.engine, b)
            fa, fb = _PROFILE_FAMILIES.get(ca.family), _PROFILE_FAMILIES.get(cb.family)
            if fa and fa == fb and not (fa == "str" and (ca.length is None or cb.length is None)):
                src_cols.append((a.name, ca))
                tgt_cols.append((b.name, cb))
        if not src_cols:
            return []
        ps = sc.column_profile(s.schema, s.name, src_cols)
        pt = tc.column_profile(t.schema, t.name, tgt_cols)
        out = []
        for (an, _), (bn, _) in zip(src_cols, tgt_cols, strict=False):
            ma, mb = ps.get(an, {}), pt.get(bn, {})
            for metric in ("nulls", "min", "max", "sum", "min_len", "max_len"):
                if metric not in ma or metric not in mb:
                    continue
                va, vb = ma[metric], mb[metric]
                if metric == "nulls" and self.empty_is_null:
                    continue  # '' becomes NULL in Oracle; null counts legitimately differ
                if not equal(va, vb, self.checks.float_tolerance, self.empty_is_null):
                    out.append(
                        Finding(
                            E,
                            Category.COLUMN_PROFILE,
                            f"{s.fqn}.{an}",
                            f"Column {metric} differs",
                            self._show(s, an, va) if metric in ("min", "max") else show(va),
                            self._show(s, an, vb) if metric in ("min", "max") else show(vb),
                            "Inspect conversion of this column (rounding, truncation, time zone).",
                            f"MV-PROFILE-{metric.upper()}",
                        )
                    )
        return out

    def _sample(self, s: Table, t: Table, cols: list, sc: Connector, tc: Connector) -> list[Finding]:
        if not s.primary_key:
            return [
                Finding(
                    I,
                    Category.ROW_SAMPLE,
                    s.fqn,
                    "Row sampling skipped: source table has no primary key",
                    rule="MV-SAMPLE-NOPK",
                )
            ]
        by_src = {a.name.lower(): (a, b) for a, b in cols}
        if any(k.lower() not in by_src for k in s.primary_key):
            return [
                Finding(
                    W,
                    Category.ROW_SAMPLE,
                    s.fqn,
                    "Row sampling skipped: PK columns not matched in target",
                    rule="MV-SAMPLE-NOPK",
                )
            ]
        usable = [
            (a, b)
            for a, b in cols
            if normalize(self.src.engine, a).family not in _SKIP_SAMPLE
            and normalize(self.tgt.engine, b).family not in _SKIP_SAMPLE
        ]
        src_key = list(s.primary_key)
        tgt_key = [by_src[k.lower()][1].name for k in src_key]
        keys = sc.first_keys(s.schema, s.name, src_key, self.checks.sample_rows)
        if not keys:
            return []
        src_rows = sc.fetch_by_keys(s.schema, s.name, src_key, [a.name for a, _ in usable], keys)
        tgt_rows = tc.fetch_by_keys(t.schema, t.name, tgt_key, [b.name for _, b in usable], keys)
        missing = [k for k in src_rows if k not in tgt_rows]
        out: list[Finding] = []
        if missing:
            out.append(
                Finding(
                    E,
                    Category.ROW_SAMPLE,
                    s.fqn,
                    f"{len(missing)} of {len(src_rows)} sampled rows not found in target by primary key",
                    [[self._show(s, kc, x) for kc, x in zip(src_key, k, strict=False)] for k in missing[:5]],
                    None,
                    "Check the load filter / CDC position for these keys.",
                    "MV-SAMPLE-MISSING",
                )
            )
        diffs: dict[str, list[Any]] = {}
        for k, row in src_rows.items():
            trow = tgt_rows.get(k)
            if trow is None:
                continue
            for a, b in usable:
                if not equal(row[a.name], trow[b.name], self.checks.float_tolerance, self.empty_is_null):
                    diffs.setdefault(a.name, []).append(
                        {
                            "key": [self._show(s, kc, x) for kc, x in zip(src_key, k, strict=False)],
                            "source": self._show(s, a.name, row[a.name]),
                            "target": self._show(s, a.name, trow[b.name]),
                        }
                    )
        for col, examples in sorted(diffs.items()):
            out.append(
                Finding(
                    E,
                    Category.ROW_SAMPLE,
                    f"{s.fqn}.{col}",
                    f"{len(examples)} of {len(src_rows)} sampled rows differ",
                    examples[:3],
                    None,
                    "Compare the conversion rule for this column.",
                    "MV-SAMPLE-DIFF",
                )
            )
        return out


def _pct(diff: int, base: int) -> str:
    return "n/a" if base == 0 else f"{diff / base:.2%}"


__all__ = ["DataComparator", "norm_key"]
