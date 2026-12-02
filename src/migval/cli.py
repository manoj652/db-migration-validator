"""`migval` command-line interface."""

from __future__ import annotations

import os
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table as RTable

from . import __version__
from .config import SERVICES, Checks, Config, Connection, Mapping, Report, Scope, load_config
from .findings import Result, Severity
from .report import verdict, write_reports
from .rules import RULES

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    rich_markup_mode="rich",
    help="Validate SQL Server / Oracle migrations to AWS, GCP and Azure.",
)
console = Console()
err = Console(stderr=True)

CONFIG_OPT = typer.Option("migval.yaml", "--config", "-c", help="Path to the YAML config.")


def _version(value: bool) -> None:
    if value:
        console.print(f"migval {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=_version, is_eager=True, help="Show the version and exit."
    ),
) -> None:
    pass


def _load(path: str) -> Config:
    try:
        return load_config(path)
    except FileNotFoundError:
        err.print(f"[red]Config not found:[/] {path}. Create one with [bold]migval init[/].")
        raise typer.Exit(2) from None
    except Exception as e:
        err.print(f"[red]Invalid config:[/] {e}")
        raise typer.Exit(2) from None


# ---------------------------------------------------------------------- init
@app.command()
def init(
    source: str = typer.Option("sqlserver", help="sqlserver | oracle"),
    target: str = typer.Option("aws/aurora-postgresql", help="<platform>/<service>, see `migval services`"),
    path: Path = typer.Option(Path("migval.yaml"), "--out", "-o"),
    force: bool = typer.Option(False, help="Overwrite an existing file."),
    policy: str = typer.Option("banking", help="banking | standard"),
) -> None:
    """Write a starter config for a source engine and a cloud target."""
    if path.exists() and not force:
        err.print(f"[red]{path} exists[/] (use --force)")
        raise typer.Exit(1)
    platform, _, service = target.partition("/")
    if platform not in SERVICES or service not in SERVICES[platform]:
        err.print(f"[red]Unknown target {target}[/]. Run [bold]migval services[/].")
        raise typer.Exit(2)
    path.write_text(starter_config(source, platform, service, policy), encoding="utf-8")
    console.print(
        f"[green]Wrote {path}[/]. Put passwords in environment variables, then run "
        f"[bold]migval test-connection -c {path}[/]."
    )


REGION_EXAMPLES = {
    "aws": "[ap-south-1, ap-south-2]          # e.g. India; EU banks: [eu-central-1, eu-west-1]",
    "gcp": "[asia-south1, asia-south2]        # e.g. India; EU banks: [europe-west3, europe-west1]",
    "azure": "[centralindia, southindia]        # e.g. India; EU banks: [germanywestcentral, westeurope]",
}


def starter_config(source: str, platform: str, service: str, policy: str = "banking") -> str:
    engine = SERVICES[platform][service]
    src = {
        "sqlserver": """  engine: sqlserver
  platform: on-prem
  host: sql01.corp.local
  port: 1433
  database: CoreBanking
  username: migval_reader
  password: ${SRC_PASSWORD}
  options:
    driver: ODBC Driver 18 for SQL Server
    TrustServerCertificate: "yes"     # only for self-signed on-prem certs""",
        "oracle": """  engine: oracle
  platform: on-prem
  host: ora01.corp.local
  port: 1521
  service_name: COREPDB
  username: migval_reader
  password: ${SRC_PASSWORD}""",
    }[source]
    hosts = {
        "postgres": "mydb.cluster-xxxx.us-east-1.rds.amazonaws.com",
        "mysql": "mydb.xxxx.rds.amazonaws.com",
        "sqlserver": "myserver.database.windows.net",
        "oracle": "mydb.xxxx.rds.amazonaws.com",
        "redshift": "mycluster.xxxx.us-east-1.redshift.amazonaws.com",
    }
    if engine == "bigquery":
        tgt = f"""  platform: {platform}
  service: {service}
  project: my-gcp-project
  dataset: core             # or leave out and map schemas -> datasets below
  location: asia-south1"""
    else:
        tgt = f"""  platform: {platform}
  service: {service}
  host: {hosts.get(engine, "target-host")}
  database: corebanking
  username: migval_reader
  password: ${{TGT_PASSWORD}}
  # region: ap-south-1        # needed for residency checks when the host name does not reveal it
  # auth: aws_iam | gcp_adc | azure_ad   (password-less; see README)"""
    snake = "true" if source == "sqlserver" and engine in ("postgres", "redshift", "mysql") else "false"
    src_schema = "dbo" if source == "sqlserver" else "CORE"
    tgt_schema = (
        "public" if engine in ("postgres", "redshift") else ("core" if engine != "sqlserver" else "dbo")
    )
    acc, cur, bal, txn, amt, typ = (
        ("Accounts", "CurrencyCode", "Balance", "Transactions", "Amount", "TxnType")
        if source == "sqlserver"
        else ("ACCOUNTS", "CURRENCY_CODE", "BALANCE", "TRANSACTIONS", "AMOUNT", "TXN_TYPE")
    )
    return f"""# migval config: {source} -> {platform}/{service}
# Secrets: use ${{ENV_VAR}} placeholders; never commit real passwords.
project: "Core banking: {source} to {service}"
policy: {policy}                   # banking = stricter severities + exact data checks

source:
{src}

target:
{tgt}

scope:
  schemas: [{src_schema}]          # empty = every user schema
  include_tables: ["*"]            # fnmatch on table or schema.table
  exclude_tables: ["*_bak", "*_old", "tmp_*"]

mapping:
  schemas: {{{src_schema}: {tgt_schema}}}
  case_insensitive: true
  snake_case: {snake}              # OrderDate <-> order_date
  tables: {{}}                     # "{src_schema}.OldName": "{tgt_schema}.new_name"
  columns: {{}}                    # "{src_schema}.Orders.CustID": "customer_id"

checks:
  schema: true
  code_objects: true
  row_counts: true
  row_count_tolerance_pct: 0
  column_profile: true             # null counts, min/max/sum per column (one scan per table)
  sample_rows: 500                 # compare N rows value by value, matched by primary key
  parallelism: 4
  ignore_rules: []                 # e.g. ["MV-IDX-MISSING", "MV-DEFAULT-DIFF"]
  ignore_objects: []               # e.g. ["{src_schema}.audit_*"]

# Control totals, computed inside each database and compared to the last decimal.
reconciliation:
  - name: Ledger balance by currency
    table: {src_schema}.{acc}
    group_by: [{cur}]
    sum: [{bal}]
  - name: Transaction volume by currency and type
    table: {src_schema}.{txn}
    group_by: [{cur}, {typ}]
    sum: [{amt}]

sensitive_data:
  detect: true                     # card, account, national-id, personal data by column name
  mask: sensitive                  # sensitive | all | none : what reports may show
  columns: {{}}                    # "{src_schema}.Customers.TaxRef": national_id  (manual tags)

residency:
  allowed_regions: {REGION_EXAMPLES.get(platform, "[]")}

evidence:
  enabled: true                    # manifest.json with SHA-256 of every report and snapshot
  signing_key_env: MIGVAL_SIGNING_KEY
  approvers: [Migration lead, Database administrator, Application / business owner, Risk & compliance]

report:
  formats: [html, json, md, junit]
  output_dir: reports
  fail_on: error                   # error | warning | never  (CI exit code)
"""


# ---------------------------------------------------------------------- services / rules
@app.command()
def services() -> None:
    """List supported platforms, services and the engine each one runs."""
    t = RTable(title="Supported endpoints", header_style="bold")
    t.add_column("platform")
    t.add_column("service")
    t.add_column("engine")
    for platform, svcs in SERVICES.items():
        for svc, eng in svcs.items():
            t.add_row(platform, svc, eng)
    console.print(t)


@app.command()
def rules() -> None:
    """List every validation rule id with its default severity."""
    t = RTable(header_style="bold")
    t.add_column("rule")
    t.add_column("severity")
    t.add_column("meaning")
    colors = {"error": "red", "warning": "yellow", "info": "blue"}
    for rid, (sev, desc) in RULES.items():
        t.add_row(rid, f"[{colors[sev]}]{sev}[/]", desc)
    console.print(t)


# ---------------------------------------------------------------------- connectivity
@app.command("test-connection")
def test_connection(config: str = CONFIG_OPT) -> None:
    """Connect to source and target and print their versions."""
    from .connectors import get_connector

    cfg = _load(config)
    ok = True
    for side, conn in (("source", cfg.source), ("target", cfg.target)):
        try:
            with get_connector(conn) as c:
                console.print(f"[green]✔ {side}[/] {conn.display()}  [dim]{c.test()}[/]")
        except Exception as e:
            ok = False
            console.print(f"[red]✘ {side}[/] {conn.display()}  {e}")
    raise typer.Exit(0 if ok else 1)


@app.command()
def snapshot(
    config: str = CONFIG_OPT,
    side: str = typer.Option("source", help="source | target"),
    out: Path = typer.Option(None, "--out", "-o", help="JSON file (default: <side>_snapshot.json)"),
) -> None:
    """Capture one side's schema to JSON (compare later, offline, with `migval diff`)."""
    from .runner import capture

    cfg = _load(config)
    snap = capture(cfg, side, lambda m: console.print(f"[dim]{m}[/]"))
    path = out or Path(f"{side}_snapshot.json")
    snap.save(path)
    console.print(f"[green]Saved {path}[/]: {len(snap.tables)} tables, {len(snap.code_objects)} code objects")


# ---------------------------------------------------------------------- compare
@app.command()
def compare(
    config: str = CONFIG_OPT,
    source_snapshot: Path | None = typer.Option(
        None, help="Use a saved source snapshot instead of connecting."
    ),
    target_snapshot: Path | None = typer.Option(
        None, help="Use a saved target snapshot instead of connecting."
    ),
    schema_only: bool = typer.Option(False, "--schema-only", help="Skip row counts and data checks."),
    sample_rows: int | None = typer.Option(None, help="Override checks.sample_rows."),
    profile: bool | None = typer.Option(
        None, "--profile/--no-profile", help="Override checks.column_profile."
    ),
    formats: str | None = typer.Option(None, "--format", "-f", help="e.g. html,json,md,junit"),
    out: Path | None = typer.Option(None, "--out", "-o", help="Report directory."),
    fail_on: str | None = typer.Option(None, help="error | warning | never"),
) -> None:
    """Compare source and target: schema, constraints, code objects and data."""
    from .runner import validate

    cfg = _load(config)
    if sample_rows is not None:
        cfg.checks.sample_rows = sample_rows
    if profile is not None:
        cfg.checks.column_profile = profile
    if formats:
        cfg.report.formats = Report(formats=formats).formats
    if fail_on:
        cfg.report.fail_on = fail_on  # type: ignore[assignment]
    out_dir = out or Path(cfg.report.output_dir)
    with console.status("Validating…") as status:
        result = validate(
            cfg, source_snapshot, target_snapshot, schema_only, out_dir, progress=lambda m: status.update(m)
        )
    _finish(result, cfg, out_dir, cfg.report.fail_on)


@app.command()
def diff(
    source: Path = typer.Argument(..., help="Source snapshot JSON"),
    target: Path = typer.Argument(..., help="Target snapshot JSON"),
    config: str | None = typer.Option(None, "--config", "-c", help="Optional config for mapping/checks."),
    schema_map: list[str] = typer.Option([], "--map", help="Schema mapping, e.g. --map dbo=public"),
    snake_case: bool = typer.Option(False, help="Match CamelCase to snake_case names."),
    formats: str = typer.Option("html,json,md", "--format", "-f"),
    out: Path = typer.Option(Path("reports"), "--out", "-o"),
    fail_on: str = typer.Option("error"),
    policy: str = typer.Option("standard", help="standard | banking"),
    allowed_region: list[str] = typer.Option(
        [], "--allowed-region", help="Approved target region (repeatable)."
    ),
    project: str | None = typer.Option(None, help="Project name shown in the report."),
) -> None:
    """Offline: compare two saved snapshots without any database connection."""
    from .runner import validate

    if config:
        cfg = _load(config)
    else:
        cfg = snapshot_config(
            source, target, schema_map, snake_case, formats, fail_on, policy, allowed_region, project
        )
    cfg.report.formats = Report(formats=formats).formats
    result = validate(cfg, source, target, schema_only=True, out_dir=out)
    _finish(result, cfg, out, fail_on)


def snapshot_config(
    source: Path,
    target: Path,
    schema_map: list[str],
    snake_case: bool,
    formats: str,
    fail_on: str,
    policy: str,
    allowed_region: list[str],
    project: str | None,
) -> Config:
    """A config for comparing two saved snapshots without a YAML file."""
    from .models import Snapshot

    s, t = Snapshot.load(source), Snapshot.load(target)
    return Config(
        project=project or f"{s.database} → {t.database}",
        policy=policy,
        residency={"allowed_regions": allowed_region},
        source=Connection(
            engine=s.engine,
            platform=s.platform or "on-prem",
            database=s.database,
            label=f"{s.engine} · {s.database}",
        ),
        target=_conn_from_snapshot(t),
        scope=Scope(),
        checks=Checks(),
        report=Report(formats=formats, fail_on=fail_on),
        mapping=Mapping(schemas=dict(m.split("=", 1) for m in schema_map), snake_case=snake_case),
    )


def _conn_from_snapshot(t) -> Connection:
    platform = t.platform or "on-prem"
    service = t.service if t.service in SERVICES.get(platform, {}) else None
    return Connection(
        platform=platform,
        service=service,
        engine=None if service else t.engine,
        database=t.database,
        label=f"{t.service or t.engine} · {t.database}",
    )


def _finish(result: Result, cfg: Config, out_dir: Path, fail_on: str) -> None:
    paths = write_reports(result, cfg.report.formats, out_dir, fail_on)
    _summary(result)
    for p in paths:
        console.print(f"  [dim]report:[/] {p}")
    if cfg.evidence.enabled:
        from .evidence import write_manifest

        m = write_manifest(result, cfg, out_dir, list(paths))
        signed = "signed" if os.environ.get(cfg.evidence.signing_key_env or "") else "unsigned"
        console.print(f"  [dim]evidence:[/] {m} ({signed})")
    if fail_on != "never" and not result.passed(Severity(fail_on)):
        raise typer.Exit(1)


@app.command("verify-evidence")
def verify_evidence(
    folder: Path = typer.Argument(Path("reports"), help="Report folder containing manifest.json"),
    key_env: str = typer.Option("MIGVAL_SIGNING_KEY", help="Env var holding the HMAC key"),
) -> None:
    """Check that reports and snapshots match the evidence manifest (and its signature)."""
    from .evidence import verify

    problems = verify(folder, os.environ.get(key_env))
    if problems:
        for p in problems:
            console.print(f"[red]✘[/] {p}")
        raise typer.Exit(1)
    console.print(f"[green]✔ evidence intact[/] {folder / 'manifest.json'}")


def _summary(result: Result) -> None:
    c = result.counts()
    v = verdict(result)
    color = "red" if c["error"] else ("yellow" if c["warning"] else "green")
    console.print()
    console.print(f"[bold]{result.source_label}[/]  →  [bold]{result.target_label}[/]")
    console.print(
        f"[bold {color}]{v}[/]  score {result.score()}/100   "
        f"[red]{c['error']} errors[/]  [yellow]{c['warning']} warnings[/]  [blue]{c['info']} info[/]"
    )
    cats = result.by_category()
    if cats:
        t = RTable(show_header=True, header_style="bold", box=None, pad_edge=False)
        t.add_column("category")
        t.add_column("errors", justify="right")
        t.add_column("warnings", justify="right")
        t.add_column("info", justify="right")
        for k, val in cats.items():
            t.add_row(k, str(val["error"]), str(val["warning"]), str(val["info"]))
        console.print(t)
    top = [f for f in result.sorted_findings() if f.severity != Severity.INFO][:10]
    if top:
        console.print("\n[bold]Top findings[/]")
        for f in top:
            col = "red" if f.severity == Severity.ERROR else "yellow"
            console.print(f"  [{col}]{f.severity.value:<7}[/] {f.object}  {f.message}")


from .agent.cli import agent_app  # noqa: E402  (sub-app imports helpers defined above)

app.add_typer(agent_app, name="agent")


if __name__ == "__main__":  # pragma: no cover
    app()
