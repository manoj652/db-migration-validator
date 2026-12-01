# Contributing

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest && ruff check . && ruff format --check .
```

* **New type rule or mapping:** add a parametrised case to `tests/test_types.py` first.
* **New rule id:** add it to `src/migval/rules.py`, then run `python scripts/gen_rules_doc.py`.
* **New engine or cloud service:** follow "Adding an engine" in [docs/architecture.md](docs/architecture.md) and add
  a service container to `.github/workflows/integration.yml`.
* **Sample data:** `examples/build_samples.py` regenerates `examples/samples/*.json`. Keep the planted defects
  documented in comments, because tests assert on them.

Live tests: `docker compose up -d && python scripts/seed_demo.py && MIGVAL_IT=1 pytest tests/integration -v`.
