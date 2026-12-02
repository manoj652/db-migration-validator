"""Append-only, hash-chained audit log of every model call, tool call and human decision.

Each line of ``agent_audit.jsonl`` is one event with the run id, a sequence number, a
timestamp, and ``prev`` / ``hash`` fields: the SHA-256 of the previous line and of this
event. Editing or deleting any line breaks the chain, which ``verify_chain`` (and
``migval agent audit``) reports. The file is opened in append mode only.

String values are scrubbed before they are written (card numbers, e-mails, long digit runs),
so a model that echoes sensitive text cannot put it in the audit trail; ``redacted`` counts
what was removed.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


def _scrub(value: Any) -> tuple[Any, int]:
    from .policy import scrub

    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, dict):
        n, out = 0, {}
        for k, v in value.items():
            out[k], m = _scrub(v)
            n += m
        return out, n
    if isinstance(value, (list, tuple)):
        n, items = 0, []
        for v in value:
            v2, m = _scrub(v)
            items.append(v2)
            n += m
        return items, n
    return value, 0


def _canonical(d: dict[str, Any]) -> str:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def _last_hash(path: Path) -> str:
    if not path.exists() or path.stat().st_size == 0:
        return GENESIS
    with path.open("rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        block = min(size, 1 << 16)
        f.seek(size - block)
        lines = f.read().splitlines()
    for raw in reversed(lines):
        if raw.strip():
            return json.loads(raw)["hash"]
    return GENESIS


class AuditLog:
    def __init__(self, path: str | Path, run_id: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.seq = 0
        self._prev = _last_hash(self.path)

    def log(self, kind: str, **data: Any) -> dict[str, Any]:
        self.seq += 1
        data, redacted = _scrub(data)
        if redacted:
            data["redacted"] = redacted
        event = {
            "run_id": self.run_id,
            "seq": self.seq,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "kind": kind,
            **data,
            "prev": self._prev,
        }
        event["hash"] = hashlib.sha256(_canonical(event).encode("utf-8")).hexdigest()
        with self.path.open("a", encoding="utf-8") as f:
            f.write(_canonical(event) + "\n")
        self._prev = event["hash"]
        return event


def read_events(path: str | Path, run_id: str | None = None) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            e = json.loads(line)
            if run_id is None or e.get("run_id") == run_id:
                out.append(e)
    return out


def verify_chain(path: str | Path) -> list[str]:
    """Empty list = every line is intact and chained to the one before it."""
    problems, prev = [], GENESIS
    p = Path(path)
    if not p.exists():
        return [f"{p} not found"]
    for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            problems.append(f"line {n}: not JSON")
            continue
        h = e.pop("hash", None)
        if e.get("prev") != prev:
            problems.append(f"line {n}: chain broken (a line before it was edited, removed or reordered)")
        if hashlib.sha256(_canonical(e).encode("utf-8")).hexdigest() != h:
            problems.append(f"line {n}: content does not match its hash (edited)")
        prev = h or ""
    return problems
