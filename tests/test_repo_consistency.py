"""Keep docs, examples and code in sync."""

import importlib.util
from pathlib import Path

import pytest

from migval.config import load_config
from migval.rules import RULES

ROOT = Path(__file__).resolve().parents[1]


def test_rules_doc_is_current():
    spec = importlib.util.spec_from_file_location("gen", ROOT / "scripts" / "gen_rules_doc.py")
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    assert (ROOT / "docs" / "rules.md").read_text(encoding="utf-8") == gen.render(), (
        "run: python scripts/gen_rules_doc.py"
    )


def test_every_emitted_rule_is_catalogued():
    import re

    src = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "src" / "migval").rglob("*.py"))
    emitted = set(re.findall(r'"(MV-[A-Z0-9_-]+)"', src)) - {"MV-TYPE-OK"}
    emitted |= {f"MV-PROFILE-{m.upper()}" for m in ("nulls", "min", "max", "sum", "min_len", "max_len")}
    assert emitted - set(RULES) == set()


@pytest.mark.parametrize("path", sorted((ROOT / "examples" / "configs").glob("*.yaml")), ids=lambda p: p.name)
def test_example_configs_load(path, monkeypatch):
    for var in ("SRC_PASSWORD", "TGT_PASSWORD", "ORA_PASSWORD", "MSSQL_SA_PASSWORD"):
        monkeypatch.setenv(var, "x")
    cfg = load_config(path)
    assert cfg.source.engine in ("sqlserver", "oracle")
    assert cfg.target.platform in ("aws", "gcp", "azure")
