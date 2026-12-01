import json
import xml.etree.ElementTree as ET

from conftest import SAMPLES
from typer.testing import CliRunner

from migval.cli import app

runner = CliRunner()


def test_diff_writes_all_reports_and_fails_on_errors(tmp_path):
    out = tmp_path / "r"
    res = runner.invoke(
        app,
        [
            "diff",
            str(SAMPLES / "sqlserver_salesdb.json"),
            str(SAMPLES / "aurora_postgres_salesdb.json"),
            "--snake-case",
            "--map",
            "dbo=public",
            "-o",
            str(out),
            "-f",
            "html,json,md,junit",
        ],
    )
    assert res.exit_code == 1, res.output
    assert "NOT READY" in res.output
    data = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert data["summary"]["counts"]["error"] == 6
    assert data["findings"][0]["severity"] == "error"
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "MV-TYPE-LENGTH" in html and "dbo.Customers.Email" in html and "<script>" in html
    md = (out / "report.md").read_text(encoding="utf-8")
    assert md.startswith("# Migration validation") and "| dbo.Orders |" in md
    suite = ET.parse(out / "junit.xml").getroot()
    assert suite.tag == "testsuite" and int(suite.get("failures")) >= 4
    assert {c.get("name") for c in suite} >= {"dbo.Orders", "database"}


def test_diff_passes_when_only_warnings(tmp_path):
    res = runner.invoke(
        app,
        [
            "diff",
            str(SAMPLES / "oracle_hr.json"),
            str(SAMPLES / "alloydb_hr.json"),
            "-o",
            str(tmp_path),
            "-f",
            "json",
        ],
    )
    assert res.exit_code == 0, res.output
    res = runner.invoke(
        app,
        [
            "diff",
            str(SAMPLES / "oracle_hr.json"),
            str(SAMPLES / "alloydb_hr.json"),
            "-o",
            str(tmp_path),
            "-f",
            "json",
            "--fail-on",
            "warning",
        ],
    )
    assert res.exit_code == 1


def test_compare_with_config_and_snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv("SRC_PASSWORD", "x")
    monkeypatch.setenv("TGT_PASSWORD", "y")
    cfg = tmp_path / "migval.yaml"
    assert runner.invoke(app, ["init", "--target", "aws/aurora-postgresql", "-o", str(cfg)]).exit_code == 0
    text = cfg.read_text().replace("ignore_rules: []", 'ignore_rules: ["MV-TYPE-*"]')
    cfg.write_text(text)
    res = runner.invoke(
        app,
        [
            "compare",
            "-c",
            str(cfg),
            "--source-snapshot",
            str(SAMPLES / "sqlserver_salesdb.json"),
            "--target-snapshot",
            str(SAMPLES / "aurora_postgres_salesdb.json"),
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
    assert res.exit_code == 1  # missing table / FK / unique index remain


def test_services_rules_version():
    assert "aurora-postgresql" in runner.invoke(app, ["services"]).output
    assert "MV-TYPE-NARROW" in runner.invoke(app, ["rules"]).output
    assert runner.invoke(app, ["--version"]).output.startswith("migval ")


def test_bad_config_exits_2(tmp_path):
    res = runner.invoke(app, ["compare", "-c", str(tmp_path / "missing.yaml")])
    assert res.exit_code == 2
