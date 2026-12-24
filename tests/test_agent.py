import json
from types import SimpleNamespace

import pytest
from conftest import CORE_SRC, CORE_TGT, LOANS_SRC, LOANS_TGT
from typer.testing import CliRunner

from migval.agent import AUDIT_FILE, ClaudeModel, MockModel, run_agent
from migval.agent import approvals as ap
from migval.agent.audit import AuditLog, verify_chain
from migval.agent.fixes import FixBuilder, FixError, apply_ops, column_patch
from migval.agent.policy import check_tool_names, scrub
from migval.agent.risk import triage
from migval.agent.tools import Session, Toolbox
from migval.cli import app, snapshot_config
from migval.compare.naming import NameMatcher
from migval.config import Mapping
from migval.findings import Category, Finding, Result, Severity
from migval.models import CheckConstraint, Column, ForeignKey, Snapshot, Table

runner = CliRunner()
CORE = ["--snake-case", "--map", "dbo=core", "--allowed-region", "ap-south-1"]


def core_cfg():
    return snapshot_config(
        CORE_SRC, CORE_TGT, ["dbo=core"], True, "json,md", "error", "banking", ["ap-south-1"], None
    )


@pytest.fixture(scope="module")
def core_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("core")
    return run_agent(core_cfg(), MockModel(), out, CORE_SRC, CORE_TGT), out


# ---------------------------------------------------------------------- end to end
def test_offline_run_triages_p1_first_and_writes_proposals(core_run):
    run, out = core_run
    assert run.stop_reason == "end_turn"
    ranked = [t for t in run.session.triaged.values() if t.finding.severity != Severity.INFO]
    assert [t.finding.rule for t in ranked[:4]] == [
        "MV-RESIDENCY",
        "MV-PCI-SAD-STORED",
        "MV-ENCRYPTION-LOST",
        "MV-ENCRYPTION-LOST",
    ]
    assert all(t.tier == 1 for t in ranked[:4]) and ranked[4].tier == 2
    assert (out / "fixes" / "proposals.json").exists() and len(list((out / "fixes").glob("FIX-*.sql"))) >= 8
    index = json.loads((out / "fixes" / "proposals.json").read_text(encoding="utf-8"))
    assert {e["status"] for e in index.values()} == {"proposed"}
    assert run.summary()["executed_statements"] == 0
    assert "none executed" in run.final_text


def test_evidence_manifest_covers_agent_outputs(core_run):
    run, out = core_run
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    paths = {f["path"] for f in m["files"]}
    assert {AUDIT_FILE, "agent_summary.md", "fixes/proposals.json"} <= paths
    assert any(p.startswith("tickets/TKT-") for p in paths)
    assert m["agent"]["run_id"] == run.run_id and m["agent"]["executed_statements"] == 0
    assert runner.invoke(app, ["verify-evidence", str(out)]).exit_code == 0


def test_audit_log_has_every_model_and_tool_call(core_run):
    run, out = core_run
    events = [json.loads(x) for x in (out / AUDIT_FILE).read_text(encoding="utf-8").splitlines()]
    kinds = [e["kind"] for e in events if e["run_id"] == run.run_id]
    assert kinds[0] == "run_start" and kinds[-1] == "run_end"
    assert kinds.count("model_request") == kinds.count("model_response") == run.turns
    assert kinds.count("tool_call") == kinds.count("tool_result") == len(run.tool_calls)
    assert verify_chain(out / AUDIT_FILE) == []


def test_simulated_revalidation_resolves_every_fix(core_run):
    run, _ = core_run
    sim = run.session.simulation
    assert sim and sim["unexplained_new"] == []
    for fid, verdict in sim["fixes"].items():
        assert verdict.startswith("resolves"), (fid, verdict)


def test_loans_run_has_no_p1(tmp_path):
    cfg = snapshot_config(LOANS_SRC, LOANS_TGT, [], False, "json", "error", "banking", ["asia-south1"], None)
    run = run_agent(cfg, MockModel(), tmp_path, LOANS_SRC, LOANS_TGT)
    assert not any(t.tier == 1 for t in run.session.triaged.values() if t.finding.severity != Severity.INFO)
    assert any("timestamp(0)" in "".join(f.statements) for f in run.session.fixes.values())


# ---------------------------------------------------------------------- tools and guardrails
def test_tool_specs_are_strict_and_allow_listed(tmp_path):
    s = Session(core_cfg(), tmp_path, "r", AuditLog(tmp_path / "a.jsonl", "r"), CORE_SRC, CORE_TGT)
    box = Toolbox(s)
    names = {t["name"] for t in box.specs()}
    assert names == {
        "run_compare",
        "snapshot",
        "reconcile",
        "read_findings",
        "explain_rule",
        "draft_fix_ddl",
        "draft_ticket",
        "revalidate",
    }
    for spec in box.specs():
        assert spec["input_schema"]["additionalProperties"] is False and spec["description"]
    out, err = box.call("read_findings", {})
    assert err and "run_compare" in out["error"]
    out, err = box.call("execute_sql", {"sql": "DROP TABLE x"})
    assert err and "not allowed" in out["error"]
    out, err = box.call("revalidate", {"mode": "yolo"})
    assert err and out["error"] == "invalid input"
    out, err = box.call("snapshot", {"side": "target"})
    assert not err and out["region"] == "us-east-1"
    assert box.call("reconcile", {})[0]["available"] is False
    with pytest.raises(AssertionError):
        check_tool_names(["execute_fix"])


def test_scrub_redacts_cards_emails_and_long_numbers():
    text, n = scrub("card 4111 1111 1111 1111, mail a.b@example.com, acct 123456789012, ref 1234567812345678")
    assert "4111" not in text and "example.com" not in text and "123456789012" not in text
    assert n == 4
    assert scrub("14 errors, 4 warnings, F-0bc962fd, 2026-12-02")[1] == 0


def test_masking_of_value_findings():
    r = Result("s", "t")
    r.add(
        Finding(
            Severity.ERROR,
            Category.ROW_SAMPLE,
            "dbo.Cards.CardNumber",
            "x",
            {"CardNumber": "4111111111111111"},
        )
    )
    r.add(Finding(Severity.ERROR, Category.ROW_SAMPLE, "dbo.Orders", "x", {"Note": "hello"}))
    r.add(Finding(Severity.ERROR, Category.DATA_TYPE, "dbo.A.Balance", "x", "decimal(19,4)", "numeric(18,2)"))
    rows = {t.finding.object: t.to_dict() for t in triage(r)}
    assert "4111111111111111" not in json.dumps(rows["dbo.Cards.CardNumber"])
    assert "withheld" in rows["dbo.Orders"]["source"]
    assert rows["dbo.A.Balance"]["source"] == "decimal(19,4)"


def test_audit_chain_detects_edits(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p, "r1")
    for i in range(3):
        log.log("x", i=i, note="card 4111111111111111")
    assert "4111111111111111" not in p.read_text(encoding="utf-8")
    AuditLog(p, "r2").log("y")  # a second writer continues the same chain
    assert verify_chain(p) == []
    lines = p.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace('"i":1', '"i":9')
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert any("line 2" in x for x in verify_chain(p))


# ---------------------------------------------------------------------- DDL for other dialects
def _pair(engine: str) -> tuple[Snapshot, Snapshot]:
    src = Snapshot(
        engine="sqlserver",
        database="d",
        tables=[
            Table(
                "dbo",
                "Accounts",
                columns=[
                    Column("Id", "bigint", 1, False, is_identity=True),
                    Column("Balance", "decimal", 2, False, precision=19, scale=4),
                    Column("Status", "char", 3, False, length=1),
                ],
                primary_key=["Id"],
                checks=[CheckConstraint("CK_Status", "([Status]='A' OR [Status]='C')")],
            ),
            Table(
                "dbo",
                "Txns",
                columns=[Column("Id", "bigint", 1, False), Column("AccountId", "bigint", 2, False)],
                foreign_keys=[ForeignKey("FK_Txns_Accounts", ["AccountId"], "dbo", "Accounts", ["Id"])],
            ),
        ],
    )
    num = "decimal"
    tgt = Snapshot(
        engine=engine,
        database="d",
        tables=[
            Table(
                "dbo",
                "Accounts",
                columns=[
                    Column("Id", "bigint", 1, False),
                    Column("Balance", num, 2, False, precision=18, scale=2),
                    Column("Status", "char", 3, True, length=1),
                ],
                primary_key=["Id"],
            ),
            Table(
                "dbo",
                "Txns",
                columns=[Column("Id", "bigint", 1, False), Column("AccountId", "bigint", 2, False)],
            ),
        ],
    )
    return src, tgt


@pytest.mark.parametrize(
    "engine,scale,notnull,fk",
    [
        (
            "sqlserver",
            "ALTER TABLE [dbo].[Accounts] ALTER COLUMN [Balance] decimal(19,4) NOT NULL;",
            "ALTER TABLE [dbo].[Accounts] ALTER COLUMN [Status] char(1) NOT NULL;",
            "ALTER TABLE [dbo].[Txns] WITH CHECK ADD CONSTRAINT [FK_Txns_Accounts] FOREIGN KEY ([AccountId]) "
            "REFERENCES [dbo].[Accounts] ([Id]);",
        ),
        (
            "mysql",
            "ALTER TABLE `dbo`.`Accounts` MODIFY COLUMN `Balance` decimal(19,4) NOT NULL;",
            "ALTER TABLE `dbo`.`Accounts` MODIFY COLUMN `Status` char(1) NOT NULL;",
            "ALTER TABLE `dbo`.`Txns` ADD CONSTRAINT `FK_Txns_Accounts` FOREIGN KEY (`AccountId`) "
            "REFERENCES `dbo`.`Accounts` (`Id`);",
        ),
    ],
)
def test_fix_ddl_other_dialects(engine, scale, notnull, fk):
    src, tgt = _pair(engine)
    b = FixBuilder(src, tgt, NameMatcher(Mapping()))

    def mk(rule, obj, source=None):
        return Finding(Severity.ERROR, Category.DATA_TYPE, obj, "m", source, rule=rule)

    assert b.build(mk("MV-TYPE-SCALE", "dbo.Accounts.Balance")).statements == [scale]
    assert b.build(mk("MV-NULL-RELAXED", "dbo.Accounts.Status")).statements == [notnull]
    fix = b.build(mk("MV-FK-MISSING", "dbo.Txns", "FK_Txns_Accounts (AccountId) -> dbo.Accounts"))
    assert fix.statements == [fk] and "LEFT JOIN" in fix.prechecks[0]
    chk = b.build(mk("MV-CHECK-MISSING", "dbo.Accounts"))
    assert "CHECK (" in chk.statements[0] and (
        "[Status]='A'" in chk.statements[0] or "`Status`='A'" in chk.statements[0]
    )
    with pytest.raises(FixError, match="ticket"):
        b.build(mk("MV-IDENTITY-LOST", "dbo.Accounts.Id"))
    with pytest.raises(FixError, match="re-provision|Re-provision"):
        b.build(mk("MV-RESIDENCY", "target"))


def test_unsupported_target_falls_back_to_ticket():
    src, tgt = _pair("bigquery")
    b = FixBuilder(src, tgt, NameMatcher(Mapping()))
    with pytest.raises(FixError, match="not supported"):
        b.build(
            Finding(Severity.ERROR, Category.DATA_TYPE, "dbo.Accounts.Balance", "m", rule="MV-TYPE-SCALE")
        )


def test_column_patch_and_simulation():
    assert column_patch("numeric(19,4)") == {
        "data_type": "numeric",
        "length": None,
        "precision": 19,
        "scale": 4,
    }
    assert column_patch("timestamptz(6)")["scale"] == 6 and column_patch("varchar(max)")["length"] == -1
    _, tgt = _pair("postgres")
    sim = apply_ops(tgt, [{"op": "nullable", "table": "dbo.Accounts", "column": "Status", "nullable": False}])
    assert (
        sim.tables[0].column("Status").nullable is False and tgt.tables[0].column("Status").nullable is True
    )


# ---------------------------------------------------------------------- Claude adapter
class _FakeMessages:
    def __init__(self, sink):
        self.sink = sink

    def create(self, **kw):
        self.sink.append(kw)
        return SimpleNamespace(
            content=[
                SimpleNamespace(type="thinking", thinking="", signature="sig"),
                SimpleNamespace(type="tool_use", id="tu_1", name="run_compare", input={}),
            ],
            stop_reason="tool_use",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0),
            model=kw["model"],
            _request_id="req_1",
        )


def test_claude_adapter_request_shape(monkeypatch):
    calls: list = []
    client = SimpleNamespace(
        messages=_FakeMessages(calls), beta=SimpleNamespace(messages=_FakeMessages(calls))
    )
    monkeypatch.delenv("MIGVAL_AGENT_MODEL", raising=False)
    reply = ClaudeModel(client=client).create("sys", [{"role": "user", "content": "hi"}], [])
    kw = calls[-1]
    assert kw["model"] == "claude-opus-5-5" and kw["thinking"] == {"type": "adaptive"}
    assert kw["output_config"] == {"effort": "high"} and kw["fallbacks"] == "default" and kw["betas"]
    assert reply.tool_uses()[0]["name"] == "run_compare" and reply.content[0] == {"type": "thinking"}
    assert reply.raw_content[0].signature == "sig"  # thinking blocks go back to the API unchanged
    monkeypatch.setenv("MIGVAL_AGENT_MODEL", "claude-haiku-5-5")
    ClaudeModel(client=client).create("sys", [], [])
    assert calls[-1]["model"] == "claude-haiku-5-5" and "fallbacks" not in calls[-1]


def test_model_error_and_refusal_stop_cleanly(tmp_path):
    class Boom:
        name = "boom"

        def create(self, *a):
            raise ConnectionError("network down")

    run = run_agent(core_cfg(), Boom(), tmp_path / "a", CORE_SRC, CORE_TGT)
    assert run.stop_reason == "model_error" and "network down" in run.final_text

    class Refuse(MockModel):
        def create(self, *a):
            r = MockModel(["x"]).create(*a)
            r.stop_reason = "refusal"
            return r

    run = run_agent(core_cfg(), Refuse(), tmp_path / "b", CORE_SRC, CORE_TGT)
    assert run.stop_reason == "refusal" and "declined" in run.final_text


# ---------------------------------------------------------------------- approvals
class FakeExec:
    def __init__(self, count=0):
        self.count, self.ran, self.closed = count, [], False

    def scalar(self, sql):
        return self.count

    def run(self, statements):
        self.ran += statements

    def close(self):
        self.closed = True


def _fresh(tmp_path):
    out = tmp_path / "r"
    run = run_agent(core_cfg(), MockModel(), out, CORE_SRC, CORE_TGT)
    by_rule = {f.rule: f.id for f in run.session.fixes.values()}
    return out, by_rule


def test_maker_checker_and_execute(tmp_path, monkeypatch):
    monkeypatch.setenv("MIGVAL_SIGNING_KEY", "k")
    out, ids = _fresh(tmp_path)
    nn, sad = ids["MV-NULL-RELAXED"], ids["MV-PCI-SAD-STORED"]
    cfg = core_cfg()
    with pytest.raises(ap.ApprovalError, match="not approved"):
        ap.execute(out, nn, cfg, FakeExec())
    with pytest.raises(ap.ApprovalError, match="maker"):
        ap.approve(out, nn, "migval-agent")
    with pytest.raises(ap.ApprovalError, match="required"):
        ap.approve(out, nn, " ")
    with pytest.raises(ap.ApprovalError, match="destructive"):
        ap.approve(out, sad, "Asha Ops")
    ap.approve(out, nn, "Asha Ops", reason="CHG-1")
    with pytest.raises(ap.ApprovalError, match="Pre-check failed"):
        ap.execute(out, nn, cfg, FakeExec(count=3))
    ex = FakeExec()
    done = ap.execute(out, nn, cfg, ex)
    assert done["status"] == "applied" and ex.ran and ex.closed
    kinds = [json.loads(x)["kind"] for x in (out / AUDIT_FILE).read_text(encoding="utf-8").splitlines()]
    assert {"approval", "precheck", "execute_failed", "applied"} <= set(kinds)
    assert verify_chain(out / AUDIT_FILE) == []
    assert runner.invoke(app, ["verify-evidence", str(out)]).exit_code == 0  # re-attested after approval


def test_approval_by_a_user_with_no_name(tmp_path, nameless):
    out, ids = _fresh(tmp_path)
    entry = ap.approve(out, ids["MV-NULL-RELAXED"], "Asha Ops")
    event = json.loads((out / AUDIT_FILE).read_text(encoding="utf-8").splitlines()[-1])
    assert event["kind"] == "approval" and event["approver"] == "Asha Ops"
    assert entry["approvals"][-1]["os_user"] == event["os_user"] == nameless  # not masked as a long number
    assert runner.invoke(app, ["verify-evidence", str(out)]).exit_code == 0


def test_edited_proposal_cannot_be_approved(tmp_path):
    out, ids = _fresh(tmp_path)
    f = out / "fixes" / f"{ids['MV-FK-MISSING']}.sql"
    f.write_text(f.read_text(encoding="utf-8").replace("NOT VALID", ""), encoding="utf-8")
    with pytest.raises(ap.ApprovalError, match="modified"):
        ap.approve(out, ids["MV-FK-MISSING"], "Asha Ops")


# ---------------------------------------------------------------------- CLI
def test_cli_agent_offline_apply_and_audit(tmp_path):
    out = tmp_path / "r"
    issue = tmp_path / "issue.md"
    args = ["agent", "--offline", "--source", str(CORE_SRC), "--target", str(CORE_TGT), *CORE, "-o", str(out)]
    res = runner.invoke(app, [*args, "--issue-out", str(issue)])
    assert res.exit_code == 0, res.output
    assert "Proposed fixes" in res.output and issue.read_text(encoding="utf-8").startswith("# migval agent")
    assert runner.invoke(app, [*args, "--fail-on", "p1"]).exit_code == 1
    res = runner.invoke(app, ["agent", "apply", "-o", str(out)])
    assert res.exit_code == 0 and "proposed" in res.output
    fid = sorted(json.loads((out / "fixes" / "proposals.json").read_text(encoding="utf-8")))[0]
    res = runner.invoke(app, ["agent", "apply", fid, "-o", str(out)])
    assert res.exit_code == 0 and "DRY RUN" in res.output and "ALTER TABLE" in res.output
    res = runner.invoke(app, ["agent", "apply", "--approve", fid, "-o", str(out)])
    assert res.exit_code == 1 and "approver" in res.output
    res = runner.invoke(app, ["agent", "apply", "--approve", fid, "--approver", "Asha Ops", "-o", str(out)])
    assert res.exit_code == 0 and "approved" in res.output and "DRY RUN" in res.output
    res = runner.invoke(app, ["agent", "apply", fid, "--execute", "-o", str(out)])
    assert res.exit_code == 2  # needs --config
    res = runner.invoke(app, ["agent", "audit", "-o", str(out)])
    assert res.exit_code == 0 and "audit chain intact" in res.output


def test_cli_agent_watch_and_bad_args(tmp_path):
    out = tmp_path / "w"
    args = ["agent", "--offline", "--source", str(CORE_SRC), "--target", str(CORE_TGT), *CORE, "-o", str(out)]
    res = runner.invoke(app, [*args, "--watch", "--interval", "1", "--max-runs", "2"])
    assert res.exit_code == 0, res.output
    starts = [x for x in (out / AUDIT_FILE).read_text(encoding="utf-8").splitlines() if '"run_start"' in x]
    assert len(starts) == 2
    assert runner.invoke(app, ["agent", "--offline"]).exit_code == 2
