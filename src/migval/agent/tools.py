"""The agent's tools: typed (pydantic), allow-listed, read-only or proposal-only.

Nothing here writes to a database. Tools may read catalogs (snapshot, compare, reconcile)
and write proposals and tickets under the report folder.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..compare.naming import NameMatcher
from ..config import Config
from ..findings import Result, Severity
from ..models import Snapshot
from ..rules import RULES
from .audit import AuditLog
from .fixes import NOT_DDL, Fix, FixBuilder, FixError, apply_ops
from .knowledge import KNOWLEDGE
from .policy import check_tool_names, scrub
from .risk import RULE_TIER, TIERS, Triaged, triage

FINDING_ID = r"^F-[0-9a-f]{8}$"
FIX_ID = r"^FIX-[0-9a-f]{8}$"


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunCompareIn(_In):
    """Run the migval validation (schema, constraints, code objects; data and control totals when live)."""

    schema_only: bool = Field(False, description="Skip data checks and reconciliation.")


class SnapshotIn(_In):
    """Describe one side's catalog snapshot (capture it first when connected live)."""

    side: Literal["source", "target"]


class ReconcileIn(_In):
    """Control totals (count and sums per group) computed in each database. Live connections only."""

    name: str | None = Field(None, max_length=200, description="One reconciliation by name; all if empty.")


class ReadFindingsIn(_In):
    """Findings in business-risk order (P1 regulatory first). Sensitive values are masked."""

    min_severity: Literal["error", "warning", "info"] = "warning"
    max_tier: int = Field(5, ge=1, le=5, description="1 = only P1 regulatory ... 5 = everything")
    rule: str | None = Field(None, pattern=r"^MV-[A-Z0-9_-]+$")
    limit: int = Field(25, ge=1, le=200)
    offset: int = Field(0, ge=0)


class ExplainRuleIn(_In):
    """What a rule checks, its usual root cause and the fix strategy."""

    rule_id: str = Field(..., pattern=r"^MV-[A-Z0-9_-]+$")


class DraftFixIn(_In):
    """Draft target-side fix DDL for one finding. Written to reports/fixes as a proposal; never run."""

    finding_id: str = Field(..., pattern=FINDING_ID)


class DraftTicketIn(_In):
    """Draft a Jira-style ticket for one or more findings (written to reports/tickets)."""

    finding_ids: list[str] = Field(..., min_length=1, max_length=25)
    summary: str = Field(..., min_length=5, max_length=200)
    notes: str | None = Field(None, max_length=4000, description="Root cause and context, in prose.")


class RevalidateIn(_In):
    """Re-run validation. simulate: apply proposed fixes to a copy of the target snapshot (no database
    touched) and report what they resolve. live: re-run against the databases after a human applied fixes."""

    mode: Literal["simulate", "live"] = "simulate"
    fix_ids: list[str] | None = Field(None, max_length=200)


@dataclass
class Tool:
    name: str
    model: type[_In]
    fn: Callable[[Any], dict[str, Any]]

    def spec(self) -> dict[str, Any]:
        schema = self.model.model_json_schema()
        schema.pop("title", None)
        desc = (self.model.__doc__ or "").strip()
        schema.pop("description", None)
        return {"name": self.name, "description": desc, "input_schema": schema}


@dataclass
class Session:
    """Everything the tools share during one agent run."""

    cfg: Config
    out_dir: Path
    run_id: str
    audit: AuditLog
    source_snapshot: Path | None = None
    target_snapshot: Path | None = None
    maker: str = "migval-agent"
    result: Result | None = None
    src: Snapshot | None = None
    tgt: Snapshot | None = None
    names: NameMatcher | None = None
    triaged: dict[str, Triaged] = field(default_factory=dict)
    baseline: dict[str, Triaged] = field(default_factory=dict)
    fixes: dict[str, Fix] = field(default_factory=dict)
    tickets: dict[str, dict[str, Any]] = field(default_factory=dict)
    reports: list[Path] = field(default_factory=list)
    simulation: dict[str, Any] | None = None

    @property
    def live(self) -> bool:
        return self.source_snapshot is None and self.target_snapshot is None

    @property
    def fixes_dir(self) -> Path:
        return self.out_dir / "fixes"

    @property
    def tickets_dir(self) -> Path:
        return self.out_dir / "tickets"


class ToolError(RuntimeError):
    pass


class Toolbox:
    def __init__(self, session: Session):
        self.s = session
        self.tools: dict[str, Tool] = {
            t.name: t
            for t in (
                Tool("run_compare", RunCompareIn, self.run_compare),
                Tool("snapshot", SnapshotIn, self.snapshot),
                Tool("reconcile", ReconcileIn, self.reconcile),
                Tool("read_findings", ReadFindingsIn, self.read_findings),
                Tool("explain_rule", ExplainRuleIn, self.explain_rule),
                Tool("draft_fix_ddl", DraftFixIn, self.draft_fix_ddl),
                Tool("draft_ticket", DraftTicketIn, self.draft_ticket),
                Tool("revalidate", RevalidateIn, self.revalidate),
            )
        }
        check_tool_names(list(self.tools))

    @property
    def allowed(self) -> frozenset[str]:
        return frozenset(self.tools)

    def specs(self) -> list[dict[str, Any]]:
        return [t.spec() for t in self.tools.values()]

    def call(self, name: str, raw: Any) -> tuple[dict[str, Any], bool]:
        """Returns (result, is_error). Never raises for model mistakes: they become tool errors."""
        tool = self.tools.get(name)
        if tool is None:
            return {"error": f"tool {name!r} is not allowed. Allowed: {sorted(self.tools)}"}, True
        try:
            args = tool.model.model_validate(raw if isinstance(raw, dict) else {})
        except ValidationError as e:
            return {"error": "invalid input", "details": json.loads(e.json(include_url=False))}, True
        try:
            return tool.fn(args), False
        except (ToolError, FixError) as e:
            return {"error": str(e)}, True

    # ------------------------------------------------------------------ helpers
    def _need_result(self) -> Result:
        if self.s.result is None:
            raise ToolError("No validation yet: call run_compare first.")
        return self.s.result

    def _load_compare(self, result: Result) -> None:
        from ..report import write_reports

        s = self.s
        s.result = result
        s.src = Snapshot.load(s.out_dir / "source_snapshot.json")
        s.tgt = Snapshot.load(s.out_dir / "target_snapshot.json")
        if not s.tgt.region and result.metadata.get("target", {}).get("region"):
            s.tgt.region = result.metadata["target"]["region"]
        s.names = NameMatcher(s.cfg.mapping)
        s.names.maybe_auto_map_schema(s.src, s.tgt)
        rows = triage(result, include_info=True)
        s.triaged = {t.id: t for t in rows}
        if not s.baseline:
            s.baseline = dict(s.triaged)
        s.reports = write_reports(result, s.cfg.report.formats, s.out_dir, s.cfg.report.fail_on)

    def _finding(self, fid: str) -> Triaged:
        t = self.s.triaged.get(fid)
        if t is None:
            raise ToolError(f"Unknown finding id {fid}: use ids from read_findings.")
        return t

    # ------------------------------------------------------------------ tools
    def run_compare(self, a: RunCompareIn) -> dict[str, Any]:
        from ..runner import validate

        s = self.s
        result = validate(
            s.cfg, s.source_snapshot, s.target_snapshot, schema_only=a.schema_only, out_dir=s.out_dir
        )
        self._load_compare(result)
        rows = [t for t in s.triaged.values() if t.finding.severity != Severity.INFO]
        by_tier: dict[str, int] = {}
        for t in rows:
            by_tier[t.priority] = by_tier.get(t.priority, 0) + 1
        return {
            "validation_run_id": result.metadata.get("run_id"),
            "source": result.source_label,
            "target": result.target_label,
            "policy": s.cfg.policy,
            "live_data_checks": bool(result.metadata.get("data_checks")),
            "counts": result.counts(),
            "score": result.score(),
            "passed": result.passed(),
            "by_priority": by_tier,
            "top": [t.to_dict() for t in rows[:5]],
            "reports": [p.name for p in s.reports],
        }

    def snapshot(self, a: SnapshotIn) -> dict[str, Any]:
        s = self.s
        path = s.source_snapshot if a.side == "source" else s.target_snapshot
        if path is None:
            from ..runner import capture

            snap = capture(s.cfg, a.side)
            path = s.out_dir / f"{a.side}_snapshot.json"
            s.out_dir.mkdir(parents=True, exist_ok=True)
            snap.save(path)
        else:
            snap = Snapshot.load(path)
        return {
            "side": a.side,
            "file": Path(path).name,
            "engine": snap.engine,
            "platform": snap.platform,
            "service": snap.service,
            "database": snap.database,
            "region": snap.region,
            "server_version": snap.server_version,
            "tables": [t.fqn for t in snap.tables][:200],
            "code_objects": len(snap.code_objects),
        }

    def reconcile(self, a: ReconcileIn) -> dict[str, Any]:
        s = self.s
        recs = [r for r in s.cfg.reconciliation if a.name in (None, r.name)]
        if not recs:
            return {"available": False, "reason": "No reconciliation configured (or no match for the name)."}
        if not s.live:
            return {
                "available": False,
                "reason": "Control totals need live connections; this run compares saved snapshots.",
            }
        if s.src is None or s.names is None or s.tgt is None:
            raise ToolError("Call run_compare first.")
        from ..compare.recon import run_reconciliations
        from ..connectors import get_connector

        with get_connector(s.cfg.source) as sc, get_connector(s.cfg.target) as tc:
            findings, summaries = run_reconciliations(recs, s.src, s.tgt, s.names, sc, tc)
        # Totals are aggregates per group: the comparison is done here, not by the model.
        return {
            "available": True,
            "results": [
                {k: v for k, v in sm.items() if k in ("name", "table", "status", "groups", "mismatches")}
                for sm in summaries
            ],
            "findings": [f.rule for f in findings],
        }

    def read_findings(self, a: ReadFindingsIn) -> dict[str, Any]:
        self._need_result()
        floor = Severity(a.min_severity).rank
        rows = [
            t
            for t in self.s.triaged.values()
            if t.finding.severity.rank >= floor
            and t.tier <= a.max_tier
            and (a.rule in (None, t.finding.rule))
        ]
        page = rows[a.offset : a.offset + a.limit]
        return {
            "total": len(rows),
            "returned": len(page),
            "order": "business risk: P1 regulatory, P2 money/data loss, P3 integrity, P4 audit/ops, P5",
            "findings": [t.to_dict() for t in page],
        }

    def explain_rule(self, a: ExplainRuleIn) -> dict[str, Any]:
        if a.rule_id not in RULES:
            raise ToolError(f"Unknown rule {a.rule_id}.")
        sev, meaning = RULES[a.rule_id]
        cause, strategy = KNOWLEDGE.get(a.rule_id, (meaning, "See the finding's recommendation."))
        tier = RULE_TIER.get(a.rule_id, 5)
        return {
            "rule": a.rule_id,
            "default_severity": sev,
            "checks": meaning,
            "priority": TIERS[tier][0],
            "business_impact": TIERS[tier][1],
            "typical_root_cause": cause,
            "fix_strategy": strategy,
            "fixable_with_ddl": a.rule_id not in NOT_DDL,
        }

    def draft_fix_ddl(self, a: DraftFixIn) -> dict[str, Any]:
        s = self.s
        t = self._finding(a.finding_id)
        assert s.src and s.tgt and s.names
        try:
            fix = FixBuilder(s.src, s.tgt, s.names).build(t.finding)
        except FixError as e:
            return {"finding_id": t.id, "ddl": False, "reason": str(e), "next": "draft_ticket"}
        s.fixes[fix.id] = fix
        path = write_fix(s.fixes_dir, fix, s.run_id, s.maker)
        s.audit.log("proposal", fix_id=fix.id, finding_id=t.id, file=path.name, sha256=_sha(path))
        return {
            "finding_id": t.id,
            "ddl": True,
            "fix_id": fix.id,
            "file": f"fixes/{path.name}",
            "title": fix.title,
            "statements": fix.statements,
            "prechecks": fix.prechecks,
            "destructive": fix.destructive,
            "status": "proposed: needs human approval (migval agent apply --approve " + fix.id + ")",
        }

    def draft_ticket(self, a: DraftTicketIn) -> dict[str, Any]:
        s = self.s
        rows = [self._finding(fid) for fid in a.finding_ids]
        summary, n1 = scrub(a.summary)
        notes, n2 = scrub(a.notes or "")
        tid = "TKT-" + hashlib.sha256("|".join(sorted(a.finding_ids)).encode()).hexdigest()[:8]
        tier = min(r.tier for r in rows)
        priority = {1: "Highest", 2: "High", 3: "High", 4: "Medium", 5: "Low"}[tier]
        fixes = [f for f in s.fixes.values() if f.finding_id in a.finding_ids]
        ticket = {
            "id": tid,
            "summary": summary,
            "priority": priority,
            "labels": sorted(
                {"migration", "migval", TIERS[tier][0].split()[0]} | {r.finding.rule or "" for r in rows}
            ),
            "components": sorted({".".join(r.finding.object.split(".")[:2]) for r in rows}),
            "findings": [r.id for r in rows],
            "fixes": [f.id for f in fixes],
            "run_id": s.run_id,
            "redactions": n1 + n2,
        }
        s.tickets[tid] = ticket
        s.tickets_dir.mkdir(parents=True, exist_ok=True)
        path = s.tickets_dir / f"{tid}.md"
        path.write_text(_ticket_md(ticket, rows, fixes, notes), encoding="utf-8")
        s.audit.log("ticket", ticket_id=tid, findings=ticket["findings"], file=path.name, sha256=_sha(path))
        return {"ticket_id": tid, "file": f"tickets/{path.name}", "priority": priority, "redactions": n1 + n2}

    def revalidate(self, a: RevalidateIn) -> dict[str, Any]:
        s = self.s
        self._need_result()
        before = {k: v for k, v in s.baseline.items() if v.finding.severity != Severity.INFO}
        if a.mode == "live":
            if not s.live:
                raise ToolError("live revalidation needs database connections; use mode=simulate.")
            self.run_compare(RunCompareIn())
            after = {k: v for k, v in s.triaged.items() if v.finding.severity != Severity.INFO}
            return _delta(before, after, s.fixes, "live")
        ids = a.fix_ids or list(s.fixes)
        unknown = [i for i in ids if i not in s.fixes]
        if unknown:
            raise ToolError(f"Unknown fix ids: {unknown}")
        if not ids:
            raise ToolError("No fixes drafted yet.")
        assert s.tgt is not None
        ops = [op for i in ids for op in s.fixes[i].ops]
        sim = apply_ops(s.tgt, ops)
        sim_dir = s.out_dir / "agent"
        sim_dir.mkdir(parents=True, exist_ok=True)
        sim_path = sim_dir / "target_snapshot.simulated.json"
        sim.save(sim_path)
        from ..runner import validate

        src_path = s.source_snapshot or (s.out_dir / "source_snapshot.json")
        res = validate(s.cfg, src_path, sim_path, schema_only=True, out_dir=None)
        after = {t.id: t for t in triage(res) if t.finding.severity != Severity.INFO}
        out = _delta(before, after, {i: s.fixes[i] for i in ids}, "simulate")
        out["note"] = "Simulated on a copy of the target snapshot; no database was changed."
        s.simulation = out
        return out


# ---------------------------------------------------------------------- outputs
def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_fix(fixes_dir: Path, fix: Fix, run_id: str, maker: str) -> Path:
    fixes_dir.mkdir(parents=True, exist_ok=True)
    path = fixes_dir / f"{fix.id}.sql"
    path.write_text(fix.sql(run_id), encoding="utf-8")
    index_path = fixes_dir / "proposals.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    prev = index.get(fix.id, {})
    sha = _sha(path)
    entry = {
        **fix.to_dict(),
        "file": path.name,
        "sha256": sha,
        "run_id": run_id,
        "maker": maker,
        "created_at": prev.get("created_at") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": prev.get("status", "proposed") if prev.get("sha256") == sha else "proposed",
        "approvals": prev.get("approvals", []) if prev.get("sha256") == sha else [],
    }
    index[fix.id] = entry
    index_path.write_text(json.dumps(index, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _caused_by(t: Triaged, fixes: dict[str, Fix]) -> str | None:
    """The fix whose finding is on the same table (or column) as a new finding, if any."""
    obj = t.finding.object.lower()
    best = None
    for f in fixes.values():
        fo = f.object.lower()
        table = ".".join(fo.split(".")[:2])
        if obj == fo or obj.startswith(fo + ".") or fo.startswith(obj + "."):
            return f.id
        if best is None and (obj == table or obj.startswith(table + ".")):
            best = f.id
    return best


def _delta(before: dict[str, Triaged], after: dict[str, Triaged], fixes: dict[str, Fix], mode: str):
    resolved = sorted(set(before) - set(after))
    new = []
    for t in after.values():
        if t.id in before:
            continue
        d = t.to_dict()
        d["caused_by"] = _caused_by(t, fixes)
        new.append(d)
    return {
        "mode": mode,
        "before": len(before),
        "after": len(after),
        "resolved": resolved,
        "remaining": [t.id for t in after.values() if t.id in before],
        "new_findings": new,
        "unexplained_new": [d["id"] for d in new if d["caused_by"] is None],
        "fixes": {
            fid: (
                "resolves " + f.finding_id if f.finding_id in resolved else "does not resolve " + f.finding_id
            )
            for fid, f in fixes.items()
        },
    }


def _ticket_md(t: dict[str, Any], rows: list[Triaged], fixes: list[Fix], notes: str) -> str:
    lines = [
        f"# {t['id']}: {t['summary']}",
        "",
        "| Field | Value |",
        "|---|---|",
        "| Type | Task |",
        f"| Priority | {t['priority']} |",
        f"| Labels | {', '.join(t['labels'])} |",
        f"| Components | {', '.join(t['components'])} |",
        f"| migval run | {t['run_id']} |",
        "",
        "## Findings",
        "",
    ]
    for r in rows:
        f = r.finding
        lines.append(f"* **{r.id}** {r.priority} · {f.severity.value} `{f.rule}` {f.object}: {f.message}")
    if notes:
        lines += ["", "## Root cause and context", "", notes]
    lines += ["", "## Proposed change", ""]
    if fixes:
        for fx in fixes:
            flag = " (DESTRUCTIVE)" if fx.destructive else ""
            lines.append(f"* `{fx.id}`{flag}: {fx.title}, see `fixes/{fx.id}.sql`")
    else:
        for r in rows:
            reason = NOT_DDL.get(r.finding.rule or "", r.finding.recommendation or "Owner to decide.")
            lines.append(f"* {r.id}: {reason}")
    lines += [
        "",
        "## Acceptance criteria",
        "",
        *[
            f"- [ ] `migval` re-run no longer reports {r.id} (`{r.finding.rule}` on {r.finding.object})"
            for r in rows
        ],
        "- [ ] Change approved by a second person (maker-checker) before it reaches the target",
        "- [ ] Evidence pack regenerated and verified (`migval verify-evidence`)",
        "",
        "_Drafted by `migval agent`. Values from sensitive columns are masked._",
        "",
    ]
    return "\n".join(lines)
