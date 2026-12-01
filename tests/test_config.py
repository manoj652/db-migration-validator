import pytest
from pydantic import ValidationError

from migval.cli import starter_config
from migval.config import SERVICES, Connection, load_config


def test_service_resolves_engine_and_port():
    c = Connection(platform="aws", service="aurora-postgresql", host="h", database="d")
    assert c.engine == "postgres" and c.port == 5432
    assert Connection(platform="azure", service="azure-sql-database").engine == "sqlserver"
    assert Connection(platform="gcp", service="bigquery", project="p").engine == "bigquery"
    assert Connection(platform="aws", service="redshift").port == 5439


def test_bad_service_and_conflicting_engine():
    with pytest.raises(ValidationError, match="Unknown service"):
        Connection(platform="aws", service="alloydb")
    with pytest.raises(ValidationError, match="runs engine"):
        Connection(platform="aws", service="rds-oracle", engine="postgres")
    with pytest.raises(ValidationError, match="Set `engine` or `service`"):
        Connection(platform="on-prem")


def test_env_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("SRC_PW", "s3cret")
    p = tmp_path / "c.yaml"
    p.write_text("""
source: {engine: sqlserver, host: h, database: d, username: u, password: "${SRC_PW}"}
target: {platform: gcp, service: cloudsql-postgresql, host: "${TGT_HOST:-10.0.0.5}", database: d}
report: {formats: "html,md"}
""")
    cfg = load_config(p)
    assert cfg.source.password == "s3cret"
    assert cfg.target.host == "10.0.0.5"
    assert cfg.report.formats == ["html", "md"]
    assert "s3cret" not in repr(cfg.source)


def test_missing_env_var_is_an_error(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("source: {engine: oracle, password: '${NOPE_NOT_SET}'}\ntarget: {engine: postgres}\n")
    with pytest.raises(ValueError, match="NOPE_NOT_SET"):
        load_config(p)


@pytest.mark.parametrize("source", ["sqlserver", "oracle"])
@pytest.mark.parametrize(
    "target", [f"{p}/{s}" for p, svcs in SERVICES.items() if p != "on-prem" for s in svcs]
)
def test_every_starter_config_is_valid(tmp_path, monkeypatch, source, target):
    monkeypatch.setenv("SRC_PASSWORD", "x")
    monkeypatch.setenv("TGT_PASSWORD", "y")
    platform, service = target.split("/")
    p = tmp_path / "m.yaml"
    p.write_text(starter_config(source, platform, service))
    cfg = load_config(p)
    assert cfg.target.service == service
