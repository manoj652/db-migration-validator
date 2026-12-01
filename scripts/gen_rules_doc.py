"""Regenerate docs/rules.md from migval.rules.RULES:  python scripts/gen_rules_doc.py"""

from pathlib import Path

from migval.rules import BANKING_ESCALATIONS, RULES

GROUPS = [
    ("Tables & columns", ("MV-TBL", "MV-SCHEMA", "MV-COL")),
    ("Data types", ("MV-TYPE", "MV-COLLATION")),
    ("Nullability, defaults, identity", ("MV-NULL", "MV-DEFAULT", "MV-IDENTITY")),
    ("Keys, indexes, constraints", ("MV-PK", "MV-FK", "MV-UQ", "MV-IDX", "MV-CHECK", "MV-WAREHOUSE")),
    ("Code objects", ("MV-CODE",)),
    ("Data", ("MV-ROWCOUNT", "MV-PROFILE", "MV-SAMPLE", "MV-DATA")),
    ("Reconciliation (control totals)", ("MV-RECON",)),
    ("Sensitive data & compliance", ("MV-PII", "MV-PCI", "MV-ENCRYPTION", "MV-RESIDENCY")),
]


def render() -> str:
    out = [
        "# Rule catalogue",
        "",
        "Generated from `src/migval/rules.py` (`python scripts/gen_rules_doc.py`). Suppress any rule with",
        "`checks.ignore_rules` (wildcards allowed, e.g. `MV-DEFAULT-*`).",
        "",
    ]
    for title, prefixes in GROUPS:
        out += [f"## {title}", "", "| Rule | Default severity | Meaning |", "|---|---|---|"]
        for rid, (sev, desc) in RULES.items():
            if rid.startswith(prefixes):
                out.append(f"| `{rid}` | {sev} | {desc} |")
        out.append("")
    out += ["## Banking policy", "", "`policy: banking` raises these to **error**:", ""]
    out += [f"* {r}" for r in BANKING_ESCALATIONS]
    out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    path = Path(__file__).resolve().parents[1] / "docs" / "rules.md"
    path.write_text(render(), encoding="utf-8")
    print(f"wrote {path}")
