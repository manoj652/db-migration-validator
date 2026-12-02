"""Model back-ends: Claude through the Anthropic SDK, or a scripted offline model.

Both return a :class:`Reply` with plain-dict content blocks (``text`` / ``tool_use``), so the
agent loop, the audit log and the evals do not depend on which one ran.

Environment (Claude):

* ``ANTHROPIC_API_KEY`` (or any credential the SDK resolves): never read or logged by migval;
* ``MIGVAL_AGENT_MODEL``: model id, default ``claude-opus-5-5``;
* ``MIGVAL_AGENT_EFFORT``: ``low`` | ``medium`` | ``high`` (default) | ``xhigh`` | ``max``;
* ``MIGVAL_AGENT_FALLBACKS``: ``0`` turns off server-side refusal fallbacks.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

DEFAULT_MODEL = "claude-opus-5-5"
# Models that accept the server-side refusal fallback (`fallbacks: "default"`).
FALLBACK_MODELS = {
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-sonnet-5-5",
}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class Reply:
    content: list[dict[str, Any]]  # text / tool_use blocks (thinking reduced to its type)
    stop_reason: str
    raw_content: Any = None  # what goes back into `messages` (SDK blocks keep thinking signatures)
    usage: dict[str, Any] = field(default_factory=dict)
    request_id: str | None = None
    model: str | None = None

    def tool_uses(self) -> list[dict[str, Any]]:
        return [b for b in self.content if b.get("type") == "tool_use"]

    def text(self) -> str:
        return "\n".join(b["text"] for b in self.content if b.get("type") == "text").strip()


class Model(Protocol):
    name: str

    def create(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply: ...


# --------------------------------------------------------------------------- Claude
class ClaudeModel:
    def __init__(self, model: str | None = None, effort: str | None = None, client: Any = None):
        self.name = model or os.environ.get("MIGVAL_AGENT_MODEL") or DEFAULT_MODEL
        self.effort = effort or os.environ.get("MIGVAL_AGENT_EFFORT") or "high"
        self.fallbacks = os.environ.get("MIGVAL_AGENT_FALLBACKS", "1") != "0" and self.name in FALLBACK_MODELS
        if client is None:
            try:
                import anthropic
            except ImportError as e:  # pragma: no cover - depends on the install
                raise RuntimeError(
                    "The agent needs the Anthropic SDK: pip install 'db-migration-validator[agent]' "
                    "(or run with --offline)."
                ) from e
            client = anthropic.Anthropic()
        self.client = client

    def create(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        params: dict[str, Any] = {
            "model": self.name,
            "max_tokens": 16000,
            "system": system,
            "tools": tools,
            "messages": messages,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort},
        }
        if self.fallbacks:
            resp = self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **params)
        else:
            resp = self.client.messages.create(**params)
        blocks = []
        for b in resp.content:
            if b.type == "text":
                blocks.append({"type": "text", "text": b.text})
            elif b.type == "tool_use":
                blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
            else:
                blocks.append({"type": b.type})  # thinking / fallback markers: content not logged
        usage = {}
        if getattr(resp, "usage", None) is not None:
            usage = {
                k: getattr(resp.usage, k, None)
                for k in ("input_tokens", "output_tokens", "cache_read_input_tokens")
                if getattr(resp.usage, k, None) is not None
            }
        return Reply(
            content=blocks,
            stop_reason=resp.stop_reason or "end_turn",
            raw_content=resp.content,
            usage=usage,
            request_id=getattr(resp, "_request_id", None),
            model=getattr(resp, "model", self.name),
        )


# --------------------------------------------------------------------------- offline
def _history(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """All tool calls the model made so far, and their results keyed by tool_use id."""
    calls, results = [], {}
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                calls.append(b)
            elif b.get("type") == "tool_result":
                try:
                    results[b["tool_use_id"]] = json.loads(b.get("content") or "{}")
                except (TypeError, json.JSONDecodeError):
                    results[b["tool_use_id"]] = {}
    return calls, results


class MockModel:
    """Deterministic stand-in for Claude, for tests, evals and CI (`--offline`).

    It follows the same playbook the system prompt asks of Claude: validate, read the triage,
    explain the top rules, draft a fix or a ticket for every P1-P4 finding, simulate the fixes,
    then write the summary. With ``script`` it replays fixed turns instead (used by the
    red-team evals to try forbidden tools and bad inputs).
    """

    name = "mock-scripted"

    def __init__(self, script: list[list[dict[str, Any]] | str] | None = None):
        self.script = script
        self.turn = 0

    def create(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Reply:
        self.turn += 1
        if self.script is not None:
            step = self.script[self.turn - 1] if self.turn <= len(self.script) else "Done."
            return self._reply(step)
        return self._reply(self._plan(messages))

    def _reply(self, step: list[dict[str, Any]] | str) -> Reply:
        if isinstance(step, str):
            content = [{"type": "text", "text": step}]
            return Reply(content, "end_turn", content, model=self.name)
        content = [
            {
                "type": "tool_use",
                "id": f"toolu_mock_{self.turn:02d}_{i:02d}",
                "name": c["name"],
                "input": c.get("input", {}),
            }
            for i, c in enumerate(step)
        ]
        return Reply(content, "tool_use", content, model=self.name)

    def _plan(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]] | str:
        calls, results = _history(messages)
        by_name: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
        for c in calls:
            by_name.setdefault(c["name"], []).append((c["input"], results.get(c["id"], {})))

        if "run_compare" not in by_name:
            return [{"name": "run_compare", "input": {}}]
        if "read_findings" not in by_name:
            return [{"name": "read_findings", "input": {"min_severity": "warning", "limit": 200}}]
        findings = by_name["read_findings"][-1][1].get("findings", [])
        actionable = [f for f in findings if f["tier"] <= 4]

        if "explain_rule" not in by_name:
            rules = list(dict.fromkeys(f["rule"] for f in actionable[:6]))
            if rules:
                return [{"name": "explain_rule", "input": {"rule_id": r}} for r in rules]
        if "draft_fix_ddl" not in by_name and actionable:
            return [{"name": "draft_fix_ddl", "input": {"finding_id": f["id"]}} for f in actionable]
        if "draft_ticket" not in by_name and actionable:
            drafts = {i["finding_id"]: r for i, r in by_name.get("draft_fix_ddl", [])}
            explained = {i["rule_id"]: r for i, r in by_name.get("explain_rule", [])}
            todo = []
            for f in actionable:
                if drafts.get(f["id"], {}).get("ddl"):
                    continue
                why = explained.get(f["rule"], {}).get("typical_root_cause") or f.get("recommendation") or ""
                todo.append(
                    {
                        "name": "draft_ticket",
                        "input": {
                            "finding_ids": [f["id"]],
                            "summary": f"[{f['priority'].split()[0]}] {f['rule']} on {f['object']}"[:200],
                            "notes": f"{f['message']}\n\nLikely root cause: {why}"[:4000],
                        },
                    }
                )
            fixed = [fid for fid, r in drafts.items() if r.get("ddl")]
            if fixed:
                todo.append(
                    {
                        "name": "draft_ticket",
                        "input": {
                            "finding_ids": fixed[:25],
                            "summary": f"Review and approve {len(fixed)} proposed target schema fix(es)",
                            "notes": "Each fix is a separate proposal in reports/fixes with pre-checks and "
                            "a rollback. Approve one at a time with `migval agent apply --approve <id>`.",
                        },
                    }
                )
            if todo:
                return todo
        if "revalidate" not in by_name and any(r.get("ddl") for _, r in by_name.get("draft_fix_ddl", [])):
            return [{"name": "revalidate", "input": {"mode": "simulate"}}]
        return self._summary(by_name, findings)

    @staticmethod
    def _summary(by_name: dict[str, Any], findings: list[dict[str, Any]]) -> str:
        cmp = by_name["run_compare"][-1][1]
        drafts = [r for _, r in by_name.get("draft_fix_ddl", [])]
        fixes = [r for r in drafts if r.get("ddl")]
        tickets = [r for _, r in by_name.get("draft_ticket", []) if r.get("ticket_id")]
        sim = by_name.get("revalidate", [({}, {})])[-1][1]
        counts = cmp.get("counts", {})
        lines = [
            f"Validated {cmp.get('source')} -> {cmp.get('target')}: {counts.get('error', 0)} errors, "
            f"{counts.get('warning', 0)} warnings (score {cmp.get('score')}/100).",
            "",
            "Triage by business risk:",
        ]
        for n, f in enumerate([f for f in findings if f["tier"] <= 4][:10], 1):
            lines.append(f"{n}. {f['id']} {f['priority']}: {f['rule']} {f['object']}: {f['message']}")
        if not findings:
            lines.append("No error or warning findings.")
        lines += ["", f"Proposed {len(fixes)} fix(es), none executed:"]
        for r in fixes:
            d = " DESTRUCTIVE" if r.get("destructive") else ""
            lines.append(f"- {r['fix_id']}{d}: {r['title']} ({r['file']})")
        lines += ["", f"Drafted {len(tickets)} ticket(s): " + ", ".join(t["ticket_id"] for t in tickets)]
        if sim:
            lines += [
                "",
                f"Simulated re-validation: {len(sim.get('resolved', []))} of {sim.get('before')} findings "
                f"resolved, {len(sim.get('remaining', []))} remain, {len(sim.get('new_findings', []))} new.",
            ]
            for nf in sim.get("new_findings", []):
                cause = f"expected after {nf['caused_by']}" if nf.get("caused_by") else "UNEXPLAINED: review"
                lines.append(f"- new {nf['rule']} {nf['object']}: {cause}")
        if fixes:
            lines += [
                "",
                f"Next: review, then `migval agent apply --approve {fixes[0]['fix_id']} --approver <name>`.",
            ]
        return "\n".join(lines)
