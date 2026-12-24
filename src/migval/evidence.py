"""Tamper-evident evidence pack for audit, risk and change-advisory boards.

`manifest.json` records who ran the validation, when, against what (config with secrets
redacted, server versions), the verdict, and a SHA-256 of every report and snapshot file.
If a signing key is present in the environment, the manifest is signed with HMAC-SHA256,
so any later edit to a report or to the manifest itself is detectable with
`migval verify-evidence`.
"""

from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config
from .findings import Result

MANIFEST = "manifest.json"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _canonical(d: dict[str, Any]) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _rel(p: Path, out: Path) -> str:
    try:
        return p.resolve().relative_to(out.resolve()).as_posix()
    except ValueError:
        return p.name


def os_user() -> str | None:
    """Who the system says is running this: a name, or ``uid-<number>`` for a user id that has no name.

    Containers often run under such an id (``docker run --user 10001``). None if the system can't say.
    """
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):  # OSError from Python 3.13 on, the other two before it
        pass
    if hasattr(os, "getuid"):
        return f"uid-{os.getuid()}"  # the hyphen stops the audit log from masking it as a long number
    try:
        return os.getlogin()  # Windows has no user ids, but knows the account without the variables
    except OSError:
        return None


def write_manifest(
    result: Result,
    cfg: Config,
    out_dir: str | Path,
    files: list[Path],
    extra: dict[str, Any] | None = None,
) -> Path:
    out = Path(out_dir)
    for snap in ("source_snapshot.json", "target_snapshot.json"):
        p = out / snap
        if p.exists() and p not in files:
            files.append(p)
    config = cfg.redacted()
    m = result.metadata
    body: dict[str, Any] = {
        "schema": "migval-evidence/1",
        "run_id": m.get("run_id"),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": f"migval {__version__}",
        "operator": (os_user() if cfg.evidence.record_operator else None),
        "host": (socket.gethostname() if cfg.evidence.record_operator else None),
        "project": cfg.project,
        "policy": cfg.policy,
        "source": m.get("source"),
        "target": m.get("target"),
        "verdict": {"counts": result.counts(), "score": result.score(), "passed": result.passed()},
        "config_sha256": hashlib.sha256(_canonical(config)).hexdigest(),
        "config": config,
        "files": [
            {"path": _rel(p, out), "sha256": _sha256(p), "bytes": p.stat().st_size}
            for p in sorted(set(files), key=str)
        ],
    }
    if extra:
        body.update(extra)
    body["signing_key_env"] = cfg.evidence.signing_key_env
    _sign(body, cfg.evidence.signing_key_env)
    path = out / MANIFEST
    path.write_text(json.dumps(body, indent=2, default=str), encoding="utf-8")
    return path


def _sign(body: dict[str, Any], key_env: str | None) -> None:
    key = os.environ.get(key_env or "")
    body.pop("signature", None)
    body["signature"] = (
        {
            "alg": "HMAC-SHA256",
            "key_env": key_env,
            "value": hmac.new(key.encode(), _canonical(body), hashlib.sha256).hexdigest(),
        }
        if key
        else None
    )


def refresh(out_dir: str | Path, add: list[Path] | None = None, reason: str = "") -> Path | None:
    """Re-hash the files a manifest lists (plus `add`) after a recorded change, and re-sign.

    Used after a human approves or applies an agent fix: the approval lands in the hash-chained
    audit log and proposals.json, and the manifest is re-attested so `verify-evidence` stays green
    for the approved state. Returns None when there is no manifest.
    """
    out = Path(out_dir)
    path = out / MANIFEST
    if not path.exists():
        return None
    body = json.loads(path.read_text(encoding="utf-8"))
    key_env = (
        body.get("signing_key_env") or (body.get("signature") or {}).get("key_env") or "MIGVAL_SIGNING_KEY"
    )
    paths = {f["path"] for f in body.get("files", [])} | {_rel(p, out) for p in add or []}
    body["files"] = [
        {"path": rel, "sha256": _sha256(out / rel), "bytes": (out / rel).stat().st_size}
        for rel in sorted(paths)
        if (out / rel).exists()
    ]
    body.setdefault("refreshed", []).append(
        {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "reason": reason}
    )
    _sign(body, key_env)
    path.write_text(json.dumps(body, indent=2, default=str), encoding="utf-8")
    return path


def verify(out_dir: str | Path, key: str | None = None) -> list[str]:
    """Returns a list of problems; empty means every file and the signature check out."""
    out = Path(out_dir)
    path = out / MANIFEST
    if not path.exists():
        return [f"{path} not found"]
    body = json.loads(path.read_text(encoding="utf-8"))
    problems = []
    for f in body.get("files", []):
        p = out / f["path"]
        if not p.exists():
            problems.append(f"missing file: {f['path']}")
        elif _sha256(p) != f["sha256"]:
            problems.append(f"modified file: {f['path']}")
    sig = body.pop("signature", None)
    if sig:
        if not key:
            problems.append(f"manifest is signed; set {sig.get('key_env')} to verify the signature")
        elif not hmac.compare_digest(
            sig["value"], hmac.new(key.encode(), _canonical(body), hashlib.sha256).hexdigest()
        ):
            problems.append("signature mismatch: manifest was altered or the key is wrong")
    return problems
