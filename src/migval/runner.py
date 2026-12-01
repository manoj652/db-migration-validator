"""Orchestrates a validation run: capture -> compare schema -> validate data -> filter."""

from __future__ import annotations

import fnmatch
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from . import __version__
from .compare.data import DataComparator
from .compare.recon import run_reconciliations
from .compare.schema import compare_schema
from .config import Config
from .connectors import get_connector
from .findings import Result
from .governance import apply_banking_policy, check_residency, check_sensitive, detect_region
from .models import Snapshot

Progress = Callable[[str], None]


def capture(cfg: Config, side: str, progress: Progress | None = None) -> Snapshot:
    conn = cfg.source if side == "source" else cfg.target
    if progress:
        progress(f"Reading {side} catalog ({conn.display()})")
    with get_connector(conn) as c:
        return c.snapshot(cfg.scope if side == "source" else _target_scope(cfg))


def _target_scope(cfg: Config):
    """Scope the target to the mapped schemas, but never filter target tables by name."""
    scope = cfg.scope.model_copy(deep=True)
    scope.include_tables, scope.exclude_tables = ["*"], []
    if scope.schemas:
        mapped = {cfg.mapping.schemas.get(s, cfg.mapping.schemas.get(s.lower(), s)) for s in scope.schemas}
        scope.schemas = sorted(mapped)
    return scope


def validate(
    cfg: Config,
    source_snapshot: str | Path | None = None,
    target_snapshot: str | Path | None = None,
    schema_only: bool = False,
    out_dir: str | Path | None = None,
    progress: Progress | None = None,
) -> Result:
    t0 = time.perf_counter()
    say = progress or (lambda _m: None)
    src = Snapshot.load(source_snapshot) if source_snapshot else capture(cfg, "source", say)
    tgt = Snapshot.load(target_snapshot) if target_snapshot else capture(cfg, "target", say)
    if out_dir:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        src.save(Path(out_dir) / "source_snapshot.json")
        tgt.save(Path(out_dir) / "target_snapshot.json")

    if not tgt.region:
        tgt.region = detect_region(cfg.target)

    result = Result(source_label=cfg.source.display(), target_label=cfg.target.display())
    say("Comparing schemas")
    cmp = compare_schema(src, tgt, cfg.mapping, cfg.checks, result)
    check_residency(tgt, cfg.residency.allowed_regions, result)
    sensitive = check_sensitive(cfg, src, tgt, cmp.names, result)

    data_ran = False
    wants_data = cfg.checks.row_counts or cfg.checks.column_profile or cfg.checks.sample_rows > 0
    live = not source_snapshot and not target_snapshot
    if wants_data and not schema_only and live:
        pairs, _, _ = cmp.names.pair_tables(src, tgt)
        say(f"Validating data in {len(pairs)} tables")
        DataComparator(
            src,
            tgt,
            cmp.names,
            cfg.checks,
            lambda: get_connector(cfg.source),
            lambda: get_connector(cfg.target),
            progress=lambda t: say(f"  checked {t}"),
            sensitive=set(sensitive),
            mask_mode=cfg.sensitive_data.mask,
        ).run(pairs, result)
        data_ran = True

    if cfg.reconciliation and not schema_only and live:
        say(f"Reconciling {len(cfg.reconciliation)} control total(s)")
        with get_connector(cfg.source) as sc, get_connector(cfg.target) as tc:
            findings, summaries = run_reconciliations(cfg.reconciliation, src, tgt, cmp.names, sc, tc)
        result.extend(findings)
        result.metadata["reconciliation"] = summaries

    if cfg.policy == "banking":
        apply_banking_policy(result)
    _apply_ignores(result, cfg.checks.ignore_rules, cfg.checks.ignore_objects)
    _recount(result)
    result.metadata.update(
        {
            "project": cfg.project,
            "run_id": str(uuid.uuid4()),
            "policy": cfg.policy,
            "approvers": cfg.evidence.approvers,
            "tool_version": __version__,
            "source": {
                "engine": src.engine,
                "platform": src.platform,
                "service": src.service,
                "version": src.server_version,
                "database": src.database,
                "captured_at": src.captured_at,
                "tables": len(src.tables),
                "objects": len(src.code_objects),
            },
            "target": {
                "engine": tgt.engine,
                "platform": tgt.platform,
                "service": tgt.service,
                "version": tgt.server_version,
                "database": tgt.database,
                "captured_at": tgt.captured_at,
                "region": tgt.region,
                "tables": len(tgt.tables),
                "objects": len(tgt.code_objects),
            },
            "data_checks": data_ran,
            "checks": cfg.checks.model_dump(by_alias=True),
            "duration_s": round(time.perf_counter() - t0, 2),
            "fail_on": cfg.report.fail_on,
        }
    )
    return result


def _recount(result: Result) -> None:
    """Per-table error/warning counts, derived from the final (filtered) findings."""
    for st in result.tables:
        if st.status == "extra_in_target":
            continue
        own = [
            f
            for f in result.findings
            if f.object.lower() == st.source.lower() or f.object.lower().startswith(st.source.lower() + ".")
        ]
        st.errors = sum(1 for f in own if f.severity.value == "error")
        st.warnings = sum(1 for f in own if f.severity.value == "warning")


def _apply_ignores(result: Result, rules: list[str], objects: list[str]) -> None:
    if not rules and not objects:
        return
    rules_u = [r.upper() for r in rules]
    keep = []
    for f in result.findings:
        if f.rule and any(fnmatch.fnmatch(f.rule.upper(), r) for r in rules_u):
            continue
        if any(fnmatch.fnmatch(f.object.lower(), o.lower()) for o in objects):
            continue
        keep.append(f)
    result.metadata["ignored"] = len(result.findings) - len(keep)
    result.findings = keep
