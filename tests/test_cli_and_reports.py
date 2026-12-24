import json
import xml.etree.ElementTree as ET

from conftest import CORE_SRC, CORE_TGT, LOANS_SRC, LOANS_TGT
from typer.testing import CliRunner

from migval.cli import app
from migval.config import load_config

runner = CliRunner()

CORE_ARGS = [
    "diff",
    str(CORE_SRC),
    str(CORE_TGT),
    "--snake-case",
    "--map",
    "dbo=core",
    "--policy",
    "banking",
    "--allowed-region",
    "ap-south-1",
]


def test_banking_diff_writes_all_reports_and_evidence(tmp_path):
    out = tmp_path / "r"
    res = runner.invoke(app, [*CORE_ARGS, "-o", str(out), "-f", "html,json,md,junit"])
    assert res.exit_code == 1, res.output
    assert "NOT READY" in res.output and "evidence:" in res.output
    data = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert data["summary"]["counts"]["error"] >= 14
    assert data["findings"][0]["severity"] == "error"
    assert data["metadata"]["policy"] == "banking" and data["metadata"]["run_id"]
    html = (out / "report.html").read_text(encoding="utf-8")
    for needle in (
        "BANKING POLICY",
        "Sensitive data",
        "Sign-off",
        "Risk &amp; compliance",
        "not approved",
        "MV-PCI-SAD-STORED",
        "dbo.Cards.CVV2",
    ):
        assert needle in html, needle
    md = (out / "report.md").read_text(encoding="utf-8")
    assert md.startswith("# Migration validation") and "## Sensitive data" in md and "NOT approved" in md
    suite = ET.parse(out / "junit.xml").getroot()
    assert suite.tag == "testsuite" and int(suite.get("failures")) >= 5
    assert {c.get("name") for c in suite} >= {"dbo.Transactions", "database"}
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert {f["path"] for f in manifest["files"]} >= {"report.html", "junit.xml", "source_snapshot.json"}
    assert runner.invoke(app, ["verify-evidence", str(out)]).exit_code == 0
    (out / "report.html").write_text("edited", encoding="utf-8")
    res = runner.invoke(app, ["verify-evidence", str(out)])
    assert res.exit_code == 1 and "modified file: report.html" in res.output


def test_evidence_is_written_for_a_user_with_no_name(tmp_path, nameless):
    out = tmp_path / "r"
    res = runner.invoke(app, [*CORE_ARGS, "-o", str(out), "-f", "json"])
    assert res.exit_code == 1 and "NOT READY" in res.output, res.output  # the verdict, not a crash
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8"))["operator"] == nameless
    assert runner.invoke(app, ["verify-evidence", str(out)]).exit_code == 0


def test_loans_passes_with_warnings_only(tmp_path):
    args = [
        "diff",
        str(LOANS_SRC),
        str(LOANS_TGT),
        "--policy",
        "banking",
        "--allowed-region",
        "asia-south1",
        "-o",
        str(tmp_path),
        "-f",
        "json",
    ]
    res = runner.invoke(app, args)
    assert res.exit_code == 0, res.output
    assert runner.invoke(app, [*args, "--fail-on", "warning"]).exit_code == 1


def test_compare_with_config_and_snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv("SRC_PASSWORD", "x")
    monkeypatch.setenv("TGT_PASSWORD", "y")
    cfg = tmp_path / "migval.yaml"
    res = runner.invoke(app, ["init", "--target", "aws/aurora-postgresql", "-o", str(cfg)])
    assert res.exit_code == 0, res.output
    loaded = load_config(cfg)
    assert loaded.policy == "banking" and loaded.reconciliation and loaded.residency.allowed_regions
    text = (
        cfg.read_text()
        .replace("ignore_rules: []", 'ignore_rules: ["MV-TYPE-*"]')
        .replace("{dbo: public}", "{dbo: core}")
    )
    cfg.write_text(text)
    res = runner.invoke(
        app,
        [
            "compare",
            "-c",
            str(cfg),
            "--source-snapshot",
            str(CORE_SRC),
            "--target-snapshot",
            str(CORE_TGT),
            "-o",
            str(tmp_path / "out"),
            "-f",
            "json",
        ],
    )
    data = json.loads((tmp_path / "out" / "report.json").read_text())
    assert not any(f["rule"].startswith("MV-TYPE") for f in data["findings"])
    assert data["metadata"]["ignored"] > 0
    assert (tmp_path / "out" / "source_snapshot.json").exists()
    assert res.exit_code == 1


def test_services_rules_version():
    assert "aurora-postgresql" in runner.invoke(app, ["services"]).output
    out = runner.invoke(app, ["rules"]).output
    assert "MV-TYPE-NARROW" in out and "MV-PCI-SAD-STORED" in out
    assert runner.invoke(app, ["--version"]).output.startswith("migval ")


def test_bad_config_exits_2(tmp_path):
    res = runner.invoke(app, ["compare", "-c", str(tmp_path / "missing.yaml")])
    assert res.exit_code == 2
