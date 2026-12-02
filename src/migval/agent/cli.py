"""`migval agent ...` commands."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table as RTable

console = Console()
err = Console(stderr=True)

agent_app = typer.Typer(
    no_args_is_help=False,
    invoke_without_command=True,
    rich_markup_mode="rich",
    help=(
        "LLM migration agent: runs migval through typed tools, triages findings by business risk, "
        "drafts fix DDL and tickets, and re-validates. It never executes DDL: fixes are proposals "
        "a human approves with [bold]migval agent apply --approve[/]."
    ),
)


@agent_app.callback()
def agent(
    ctx: typer.Context,
    source: Path | None = typer.Option(None, "--source", help="Source snapshot JSON (offline mode)."),
    target: Path | None = typer.Option(None, "--target", help="Target snapshot JSON (offline mode)."),
    config: str | None = typer.Option(
        None, "--config", "-c", help="Config (live, or with --source/--target)."
    ),
    schema_map: list[str] = typer.Option([], "--map", help="Schema mapping for snapshots, e.g. dbo=core"),
    snake_case: bool = typer.Option(False, help="Match CamelCase to snake_case names."),
    policy: str = typer.Option("banking", help="banking | standard (snapshots without a config)"),
    allowed_region: list[str] = typer.Option([], "--allowed-region", help="Approved target region."),
    project: str | None = typer.Option(None, help="Project name for the reports."),
    formats: str = typer.Option("html,json,md", "--format", "-f"),
    out: Path = typer.Option(Path("reports"), "--out", "-o", help="Report folder."),
    offline: bool = typer.Option(False, "--offline", help="Scripted mock model: no API key, deterministic."),
    model: str | None = typer.Option(
        None, help="Claude model id (default $MIGVAL_AGENT_MODEL or claude-opus-5-5)."
    ),
    task: str | None = typer.Option(None, help="Override the instruction given to the agent."),
    max_turns: int = typer.Option(25, min=1, max=100),
    watch: bool = typer.Option(False, "--watch", help="Keep running: re-validate every --interval seconds."),
    interval: int = typer.Option(3600, min=1, help="Seconds between --watch runs."),
    max_runs: int = typer.Option(0, hidden=True, help="Stop --watch after N runs (0 = forever)."),
    issue_out: Path | None = typer.Option(None, help="Also write the triage summary here (issue body)."),
    fail_on: str = typer.Option("never", help="never | p1 | error: exit 1 when such findings remain."),
) -> None:
    """Run the agent (default command)."""
    if ctx.invoked_subcommand:
        return
    from ..cli import _load, snapshot_config

    if config:
        cfg = _load(config)
        cfg.report.formats = formats.split(",")
    elif source and target:
        cfg = snapshot_config(
            source, target, schema_map, snake_case, formats, "error", policy, allowed_region, project
        )
    else:
        err.print("[red]Give --source and --target snapshots, or a --config for live databases.[/]")
        raise typer.Exit(2)

    n = 0
    code = 0
    while True:
        n += 1
        code = _run_once(cfg, source, target, out, offline, model, task, max_turns, issue_out, fail_on)
        if not watch or (max_runs and n >= max_runs):
            break
        console.print(f"[dim]--watch: next run in {interval}s (Ctrl+C to stop)[/]")
        try:
            time.sleep(interval)
        except KeyboardInterrupt:  # pragma: no cover
            break
    raise typer.Exit(code)


def _run_once(cfg, source, target, out, offline, model, task, max_turns, issue_out, fail_on) -> int:
    from .agent import run_agent
    from .model import ClaudeModel, MockModel

    try:
        llm = MockModel() if offline else ClaudeModel(model=model)
    except RuntimeError as e:
        err.print(f"[red]{e}[/]")
        return 2
    with console.status(f"Agent running ({llm.name})…"):
        run = run_agent(cfg, llm, out, source, target, task=task, max_turns=max_turns)
    s = run.session
    console.print(f"[bold]migval agent[/] run {run.run_id} · model {run.model} · {run.turns} turns")
    console.print()
    console.print(run.final_text, markup=False, highlight=False)
    console.print()
    if s.fixes:
        t = RTable(title="Proposed fixes (not executed)", header_style="bold")
        t.add_column("fix")
        t.add_column("rule")
        t.add_column("change")
        for f in s.fixes.values():
            t.add_row(f.id, f.rule, ("[red]DESTRUCTIVE[/] " if f.destructive else "") + f.title)
        console.print(t)
    console.print(f"  [dim]summary:[/] {out / 'agent_summary.md'}")
    console.print(f"  [dim]audit:[/]   {out / 'agent_audit.jsonl'}")
    if issue_out:
        Path(issue_out).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out / "agent_summary.md", issue_out)
    if run.stop_reason == "model_error":
        return 2
    remaining = [t for t in s.triaged.values() if t.finding.severity.value != "info"]
    if fail_on == "p1" and any(t.tier == 1 for t in remaining):
        return 1
    if fail_on == "error" and any(t.finding.severity.value == "error" for t in remaining):
        return 1
    return 0


@agent_app.command()
def apply(
    fix_id: str | None = typer.Argument(None, help="Show this proposal (dry run)."),
    approve: str | None = typer.Option(None, "--approve", help="Approve this proposal (FIX-...)."),
    approver: str | None = typer.Option(None, help="Name of the person approving (not the agent)."),
    reason: str | None = typer.Option(None, help="Why it is approved (change ticket, CAB ref)."),
    confirm_destructive: bool = typer.Option(False, "--confirm-destructive"),
    execute: bool = typer.Option(
        False, "--execute", help="Run an APPROVED fix on the target (needs --config). Default: dry run."
    ),
    config: str | None = typer.Option(None, "--config", "-c"),
    out: Path = typer.Option(Path("reports"), "--out", "-o", help="Report folder with fixes/."),
) -> None:
    """List, show, approve (maker-checker) and, only after approval, execute fix proposals."""
    from . import approvals as ap

    target_id = approve or fix_id
    try:
        if approve:
            entry = ap.approve(out, approve, approver or "", reason, confirm_destructive)
            console.print(f"[green]✔ {approve} approved[/] by {entry['approvals'][-1]['approver']}")
        if target_id is None:
            _list(out)
            return
        entry, sql = ap.get(out, target_id)
        console.print(sql, markup=False, highlight=False)
        if not execute:
            console.print(
                f"[yellow]DRY RUN[/]: nothing executed. Status: [bold]{entry['status']}[/]. "
                + (
                    f'Approve with: migval agent apply --approve {target_id} --approver "<name>"'
                    if entry["status"] == "proposed"
                    else f"Execute with: migval agent apply {target_id} --execute -c <config>"
                )
            )
            return
        if not config:
            err.print("[red]--execute needs --config with the target connection.[/]")
            raise typer.Exit(2)
        from ..cli import _load

        done = ap.execute(out, target_id, _load(config))
        console.print(
            f"[green]✔ {target_id} applied[/] at {done['applied_at']}. Re-run the agent to confirm."
        )
    except ap.ApprovalError as e:
        err.print(f"[red]✘ {e}[/]")
        raise typer.Exit(1) from None


def _list(out: Path) -> None:
    from .approvals import load_index

    index = load_index(out)
    if not index:
        console.print(f"No proposals in {out / 'fixes'}. Run [bold]migval agent[/] first.")
        return
    t = RTable(title=f"Fix proposals in {out / 'fixes'}", header_style="bold")
    for c in ("fix", "status", "rule", "change", "approvals"):
        t.add_column(c)
    for fid, e in sorted(index.items()):
        t.add_row(
            fid,
            e["status"],
            e["rule"],
            ("[red]DESTRUCTIVE[/] " if e.get("destructive") else "") + e["title"],
            ", ".join(a["approver"] for a in e.get("approvals", [])) or "-",
        )
    console.print(t)


@agent_app.command()
def audit(
    out: Path = typer.Option(Path("reports"), "--out", "-o"),
    run: str | None = typer.Option(None, help="Only this run id."),
) -> None:
    """Verify the hash chain of agent_audit.jsonl and summarise each run."""
    from .agent import AUDIT_FILE
    from .audit import read_events, verify_chain

    path = out / AUDIT_FILE
    problems = verify_chain(path)
    events = read_events(path, run)
    runs: dict[str, dict[str, int]] = {}
    for e in events:
        c = runs.setdefault(e["run_id"], {})
        c[e["kind"]] = c.get(e["kind"], 0) + 1
    t = RTable(header_style="bold")
    t.add_column("run")
    t.add_column("events")
    for rid, c in runs.items():
        t.add_row(rid, ", ".join(f"{k}={v}" for k, v in sorted(c.items())))
    console.print(t)
    if problems:
        for p in problems:
            console.print(f"[red]✘[/] {p}")
        raise typer.Exit(1)
    console.print(f"[green]✔ audit chain intact[/] {path} ({len(events)} events)")
