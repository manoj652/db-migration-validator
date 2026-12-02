"""Maker-checker for agent fixes: humans approve, humans apply.

* A proposal (``reports/fixes/FIX-*.sql``) is made by the agent: the maker.
* ``migval agent apply --approve FIX-id --approver NAME`` records the checker's approval,
  after checking the file still matches the hash recorded when it was drafted. The approver
  must be a named person and cannot be the maker.
* Destructive fixes (e.g. dropping a stored CVV column) also need ``--confirm-destructive``.
* Nothing runs unless ``--execute`` is given with a config: then the pre-checks run first
  (each must return 0), and the statements run in one transaction on the target.
* Every decision lands in the hash-chained ``agent_audit.jsonl`` and the evidence manifest
  is re-attested.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .agent import AUDIT_FILE
from .audit import AuditLog

MAKERS = {"migval-agent", "agent", "claude", "mock-scripted"}


class ApprovalError(RuntimeError):
    pass


def _index_path(out_dir: Path) -> Path:
    return out_dir / "fixes" / "proposals.json"


def load_index(out_dir: str | Path) -> dict[str, dict[str, Any]]:
    p = _index_path(Path(out_dir))
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _save_index(out_dir: Path, index: dict[str, Any]) -> None:
    _index_path(out_dir).write_text(json.dumps(index, indent=2, sort_keys=True), encoding="utf-8")


def get(out_dir: str | Path, fix_id: str) -> tuple[dict[str, Any], str]:
    """The proposal and its SQL, after checking the file was not edited since it was drafted."""
    out = Path(out_dir)
    entry = load_index(out).get(fix_id)
    if entry is None:
        raise ApprovalError(f"No proposal {fix_id} in {out / 'fixes'}")
    path = out / "fixes" / entry["file"]
    if not path.exists():
        raise ApprovalError(f"{path} is missing")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ApprovalError(
            f"{path.name} was modified after the agent drafted it (hash mismatch): re-run the agent "
            "or review the change and draft it again; edited proposals cannot be approved."
        )
    return entry, data.decode("utf-8")


def _audit(out: Path) -> AuditLog:
    return AuditLog(out / AUDIT_FILE, "human-" + uuid.uuid4().hex[:12])


def approve(
    out_dir: str | Path,
    fix_id: str,
    approver: str,
    reason: str | None = None,
    confirm_destructive: bool = False,
) -> dict[str, Any]:
    out = Path(out_dir)
    entry, _ = get(out, fix_id)
    who = (approver or "").strip()
    if not who:
        raise ApprovalError("--approver is required: the name of the person approving (maker-checker).")
    if who.lower() in MAKERS or who.lower() == str(entry.get("maker", "")).lower():
        raise ApprovalError("The approver cannot be the maker of the proposal (maker-checker).")
    if entry.get("destructive") and not confirm_destructive:
        raise ApprovalError(f"{fix_id} is destructive: add --confirm-destructive after data-owner sign-off.")
    if entry.get("status") == "applied":
        raise ApprovalError(f"{fix_id} is already applied.")
    index = load_index(out)
    record = {
        "approver": who,
        "os_user": getpass.getuser(),
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reason": reason,
        "sha256": entry["sha256"],
    }
    index[fix_id].setdefault("approvals", []).append(record)
    index[fix_id]["status"] = "approved"
    _save_index(out, index)
    _audit(out).log("approval", fix_id=fix_id, **record)
    _refresh(out, f"{fix_id} approved by {who}")
    return index[fix_id]


def execute(out_dir: str | Path, fix_id: str, cfg: Any, executor: Any = None) -> dict[str, Any]:
    """Run an approved fix on the target. Pre-checks first; all statements in one transaction."""
    out = Path(out_dir)
    entry, _ = get(out, fix_id)
    if entry.get("status") != "approved" or not entry.get("approvals"):
        raise ApprovalError(f"{fix_id} is not approved: run --approve first.")
    if entry["approvals"][-1]["sha256"] != entry["sha256"]:
        raise ApprovalError(f"{fix_id} changed after approval: approve it again.")
    if cfg.target.engine != entry["dialect"]:
        raise ApprovalError(f"{fix_id} is {entry['dialect']} DDL but the target is {cfg.target.engine}.")
    audit = _audit(out)
    audit.log("execute_start", fix_id=fix_id, target=cfg.target.display())
    if executor is None:
        executor = _db_executor(cfg)
    try:
        for q in entry.get("prechecks", []):
            n = executor.scalar(q)
            audit.log("precheck", fix_id=fix_id, sql=q, result=n)
            if n not in (0, None):
                raise ApprovalError(f"Pre-check failed ({n} rows): {q}")
        executor.run(entry["statements"])
    except Exception as e:
        audit.log("execute_failed", fix_id=fix_id, error=f"{type(e).__name__}: {e}")
        raise
    finally:
        executor.close()
    index = load_index(out)
    index[fix_id]["status"] = "applied"
    index[fix_id]["applied_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _save_index(out, index)
    audit.log("applied", fix_id=fix_id, statements=len(entry["statements"]))
    _refresh(out, f"{fix_id} applied")
    return index[fix_id]


def _refresh(out: Path, reason: str) -> None:
    from ..evidence import refresh

    refresh(out, [out / AUDIT_FILE, _index_path(out)], reason)


class _DbExecutor:
    def __init__(self, cfg: Any):
        from ..connectors import get_connector

        self.c = get_connector(cfg.target).open()

    def scalar(self, sql: str) -> Any:
        return self.c.scalar(sql.rstrip(";"))

    def run(self, statements: list[str]) -> None:
        db = self.c._db
        cur = db.cursor()
        try:
            for st in statements:
                if st.lstrip().startswith("--"):
                    continue
                cur.execute(st)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            cur.close()

    def close(self) -> None:
        self.c.close()


def _db_executor(cfg: Any) -> _DbExecutor:
    return _DbExecutor(cfg)
