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


def write_manifest(result: Result, cfg: Config, out_dir: str | Path, files: list[Path]) -> Path:
    out = Path(out_dir)
    for extra in ("source_snapshot.json", "target_snapshot.json"):
        p = out / extra
        if p.exists() and p not in files:
            files.append(p)
    config = cfg.redacted()
    m = result.metadata
    body: dict[str, Any] = {
        "schema": "migval-evidence/1",
        "run_id": m.get("run_id"),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": f"migval {__version__}",
        "operator": (getpass.getuser() if cfg.evidence.record_operator else None),
        "host": (socket.gethostname() if cfg.evidence.record_operator else None),
        "project": cfg.project,
        "policy": cfg.policy,
        "source": m.get("source"),
        "target": m.get("target"),
        "verdict": {"counts": result.counts(), "score": result.score(), "passed": result.passed()},
        "config_sha256": hashlib.sha256(_canonical(config)).hexdigest(),
        "config": config,
        "files": [
            {"path": p.name, "sha256": _sha256(p), "bytes": p.stat().st_size} for p in sorted(files, key=str)
        ],
    }
    key = os.environ.get(cfg.evidence.signing_key_env or "")
    body["signature"] = (
        {
            "alg": "HMAC-SHA256",
            "key_env": cfg.evidence.signing_key_env,
            "value": hmac.new(key.encode(), _canonical(body), hashlib.sha256).hexdigest(),
        }
        if key
        else None
    )
    path = out / MANIFEST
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
