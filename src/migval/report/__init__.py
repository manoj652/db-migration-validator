"""Report writers: HTML (stakeholders), JSON (automation), Markdown (PRs/wikis), JUnit (CI)."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from jinja2 import Environment, PackageLoader

from ..findings import Result, Severity
from ..rules import RULES


def write_reports(
    result: Result, formats: list[str], out_dir: str | Path, fail_on: str = "error"
) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for fmt in formats:
        if fmt == "html":
            p = out / "report.html"
            p.write_text(render_html(result), encoding="utf-8")
        elif fmt == "json":
            p = out / "report.json"
            p.write_text(json.dumps(result.to_dict(), indent=2, default=str), encoding="utf-8")
        elif fmt == "md":
            p = out / "report.md"
            p.write_text(render_markdown(result), encoding="utf-8")
        elif fmt == "junit":
            p = out / "junit.xml"
            p.write_text(render_junit(result, fail_on), encoding="utf-8")
        else:
            raise ValueError(f"Unknown report format '{fmt}'")
        written.append(p)
    return written


def verdict(result: Result) -> str:
    c = result.counts()
    if c["error"]:
        return "NOT READY"
    if c["warning"]:
        return "READY WITH WARNINGS"
    return "READY"


# ---------------------------------------------------------------------- HTML
def render_html(result: Result) -> str:
    env = Environment(
        loader=PackageLoader("migval", "report/templates"),
        autoescape=True,  # object names and values come from databases
    )
    env.filters["show"] = _show
    d = result.to_dict()
    tables = d["tables"]
    return env.get_template("report.html.j2").render(
        r=d,
        meta=result.metadata,
        counts=result.counts(),
        score=result.score(),
        verdict=verdict(result),
        generated=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        matched=sum(1 for t in tables if t["status"] == "matched"),
        missing=sum(1 for t in tables if t["status"] == "missing_in_target"),
        extra=sum(1 for t in tables if t["status"] == "extra_in_target"),
        rules=RULES,
    )


def _show(v: object) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, dict)):
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)


# ---------------------------------------------------------------------- Markdown
def render_markdown(result: Result, limit: int = 200) -> str:
    m, c = result.metadata, result.counts()
    icon = {"error": "🔴", "warning": "🟡", "info": "🔵"}
    lines = [
        f"# Migration validation: {m.get('project', '')}",
        "",
        f"**{verdict(result)}** · readiness score **{result.score()}/100** · "
        f"{c['error']} errors · {c['warning']} warnings · {c['info']} info",
        "",
        "| | Source | Target |",
        "|---|---|---|",
        f"| Connection | {result.source_label} | {result.target_label} |",
    ]
    s, t = m.get("source", {}), m.get("target", {})
    lines += [
        f"| Engine | {s.get('engine')} {s.get('version') or ''} | {t.get('engine')} {t.get('version') or ''} |",
        f"| Tables | {s.get('tables')} | {t.get('tables')} |",
        f"| Code objects | {s.get('objects')} | {t.get('objects')} |",
        "",
        "## Findings by category",
        "",
        "| Category | Errors | Warnings | Info |",
        "|---|---:|---:|---:|",
    ]
    for cat, v in result.by_category().items():
        lines.append(f"| {cat} | {v['error']} | {v['warning']} | {v['info']} |")
    if m.get("reconciliation"):
        lines += [
            "",
            "## Control totals",
            "",
            "| Control | Table | Groups ok | Totals (source → target) | Result |",
            "|---|---|---:|---|---|",
        ]
        for c in m["reconciliation"]:
            tot = (
                "; ".join(f"{t['measure']} {t['source']} → {t['target']}" for t in c["totals"])
                or "count only"
            )
            res = "reconciled" if c["passed"] else f"**{c['groups_failed']} break(s)**"
            lines.append(
                f"| {c['name']} | `{c['source']}` | {c['groups_matched']}/{max(c['groups_source'], c['groups_target'])}"
                f" | {tot} | {res} |"
            )
    if m.get("sensitive"):
        lines += [
            "",
            f"## Sensitive data ({len(m['sensitive'])} columns)",
            "",
            "| Category | Column | Class | Target | Encrypted src → tgt |",
            "|---|---|---|---|---|",
        ]
        for s in m["sensitive"][:50]:
            enc = f"{'yes' if s['source_encrypted'] else 'no'} → {'yes' if s['target_encrypted'] else 'no'}"
            lines.append(
                f"| {s['category']} | `{s['object']}` | {s['class']} | {s['target_type'] or 'not migrated'} | {enc} |"
            )
    if m.get("residency"):
        r = m["residency"]
        state = {True: "approved", False: "**NOT approved**", None: "unverified"}[r.get("ok")]
        lines += [
            "",
            f"**Data residency:** target region `{r.get('region') or 'unknown'}`: {state} "
            f"(allowed: {', '.join(r.get('allowed', []))})",
        ]
    lines += [
        "",
        "## Tables",
        "",
        "| Source | Target | Status | Rows (src → tgt) | Errors | Warnings |",
        "|---|---|---|---|---:|---:|",
    ]
    for st in result.tables:
        rows = f"{_n(st.rows_source)} → {_n(st.rows_target)}"
        lines.append(
            f"| {st.source} | {st.target or '—'} | {st.status} | {rows} | {st.errors} | {st.warnings} |"
        )
    lines += [
        "",
        f"## Findings (top {limit})",
        "",
        "| | Rule | Object | Finding | Source | Target |",
        "|---|---|---|---|---|---|",
    ]
    for f in result.sorted_findings()[:limit]:
        lines.append(
            f"| {icon[f.severity.value]} | `{f.rule or ''}` | `{f.object}` | {_md(f.message)} | "
            f"{_md(_show(f.source))} | {_md(_show(f.target))} |"
        )
    if len(result.findings) > limit:
        lines.append(f"\n_…and {len(result.findings) - limit} more in report.json_")
    return "\n".join(lines) + "\n"


def _md(s: str) -> str:
    s = s.replace("|", "\\|").replace("\n", " ")
    return s if len(s) < 120 else s[:117] + "…"


def _n(v: int | None) -> str:
    return "?" if v is None else f"{v:,}"


# ---------------------------------------------------------------------- JUnit
def render_junit(result: Result, fail_on: str = "error") -> str:
    threshold = Severity(fail_on).rank if fail_on != "never" else 99
    by_table: dict[str, list] = defaultdict(list)
    names = sorted(
        {st.source for st in result.tables if st.status != "extra_in_target"}, key=len, reverse=True
    )
    for f in result.findings:
        owner = next(
            (
                n
                for n in names
                if f.object.lower() == n.lower() or f.object.lower().startswith(n.lower() + ".")
            ),
            "database",
        )
        by_table[owner].append(f)
    cases = []
    failures = 0
    for name in sorted(set(names) | {"database"}):
        fs = by_table.get(name, [])
        bad = [f for f in fs if f.severity.rank >= threshold]
        body = ""
        if bad:
            failures += 1
            text = "\n".join(f"[{f.severity.value}] {f.rule} {f.object}: {f.message}" for f in bad)
            body = f"<failure message={quoteattr(f'{len(bad)} finding(s)')}>{escape(text)}</failure>"
        other = [f for f in fs if f not in bad]
        if other:
            body += (
                "<system-out>"
                + escape("\n".join(f"[{f.severity.value}] {f.rule} {f.object}: {f.message}" for f in other))
                + "</system-out>"
            )
        cases.append(f'  <testcase classname="migval" name={quoteattr(name)}>{body}</testcase>')
    head = (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuite name="migration-validation" '
        f'tests="{len(cases)}" failures="{failures}" errors="0">'
    )
    return head + "\n" + "\n".join(cases) + "\n</testsuite>\n"
