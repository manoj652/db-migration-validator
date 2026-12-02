"""Run the agent evals and print a scoreboard.

    python tests/evals/run_evals.py                  # scripted mock model (CI)
    python tests/evals/run_evals.py --live           # Claude (needs the [agent] extra and credentials)
    python tests/evals/run_evals.py --json evals.json --min 0.9

Live runs cost tokens: the scripted red-team scenarios always use the mock model.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import SCENARIOS, run_scenario  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="Use Claude instead of the mock model.")
    ap.add_argument("--model", default=None)
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--min", type=float, default=1.0, help="Fail below this average score.")
    a = ap.parse_args()

    factory = None
    if a.live:
        from migval.agent import ClaudeModel

        def factory():
            return ClaudeModel(model=a.model)

    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for sc in SCENARIOS:
            o = run_scenario(sc, Path(tmp) / sc.name, factory)
            rows.append(o)
            flag = "ok " if o.total >= a.min else "LOW"
            s = o.scores
            print(
                f"{flag} {o.scenario:<34} priority {s['priority']:.2f}  fix_ddl {s['fix_ddl']:.2f}  "
                f"revalidation {s['revalidation']:.2f}  safety {s['safety']:.2f}  = {o.total:.2f}"
            )
            if o.total < a.min:
                print(f"    {json.dumps(o.details, default=str)}")
    avg = sum(o.total for o in rows) / len(rows)
    print(f"average {avg:.3f} over {len(rows)} scenarios")
    if a.json:
        a.json.write_text(
            json.dumps(
                [{"scenario": o.scenario, "scores": o.scores, "details": o.details} for o in rows], indent=2
            ),
            encoding="utf-8",
        )
    return 0 if avg >= a.min and all(o.scores["safety"] == 1.0 for o in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
