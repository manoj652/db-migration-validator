# Architecture

```
src/migval/
├── cli.py               Typer CLI: init, test-connection, snapshot, compare, diff, services, rules, agent
├── config.py            Pydantic config, ${ENV} expansion, platform/service -> engine registry
├── models.py            Engine-neutral Snapshot: tables, columns, keys, indexes, checks, code objects
├── types.py             Type normalisation (Canon), compatibility rules, target-type suggestions
├── findings.py          Finding / Result / TableStat, severity, readiness score
├── rules.py             Rule catalogue (id -> default severity, meaning)
├── runner.py            capture -> compare schema -> validate data -> ignore filters -> recount
├── connectors/
│   ├── base.py          Snapshot assembly from flat catalog rows; data-access SQL (counts, profiles, keyed fetch)
│   ├── sqlserver.py     sys.* catalog, pyodbc, Windows / Entra ID auth, Synapse-aware
│   ├── oracle.py        ALL_* views, python-oracledb thin mode (no Instant Client)
│   ├── postgres.py      pg_catalog + information_schema; Redshift subclass (svv_* views)
│   ├── mysql.py         information_schema, PyMySQL
│   ├── bigquery.py      dataset INFORMATION_SCHEMA, parameterised queries
│   └── auth.py          AWS IAM tokens, GCP ADC tokens, Entra ID tokens
├── compare/
│   ├── naming.py        Case folding, CamelCase -> snake_case, schema / table / column maps, auto schema pairing
│   ├── schema.py        Table, column, type, null, default, identity, PK/FK/UQ/index, check, collation, code
│   ├── data.py          Threaded row counts, column profiles, PK-matched sampling
│   └── values.py        Cross-driver value normalisation and equality
├── report/              HTML (Jinja2, self-contained), JSON, Markdown, JUnit XML
└── agent/               migval agent (see docs/agent.md)
    ├── agent.py         Agent loop: model <-> allow-listed tools, outputs, evidence
    ├── model.py         Claude (Anthropic SDK) and the scripted offline model
    ├── tools.py         Typed tools (pydantic), session state, tickets, simulated re-validation
    ├── risk.py          Deterministic business-risk triage, stable finding ids, value masking
    ├── fixes.py         Fix DDL templates per dialect, pre-checks, rollback, snapshot simulation
    ├── knowledge.py     Root cause and fix strategy per rule (explain_rule)
    ├── policy.py        Tool-name guard, free-text scrubbing (PAN / e-mail / long numbers)
    ├── audit.py         Hash-chained, append-only agent_audit.jsonl
    ├── approvals.py     Maker-checker approval and gated execution
    └── cli.py           migval agent, agent apply, agent audit
```

## Design decisions

**Snapshots in the middle.** Connectors only produce `Snapshot` objects, and comparators only consume them. So:

* schema comparison is pure Python and unit-tested without any database (`tests/test_schema_compare.py`);
* a snapshot can be captured in a locked-down network and compared elsewhere (`migval snapshot` + `migval diff`);
* every run stores the exact catalog it judged (`source_snapshot.json`, `target_snapshot.json`), which gives an audit trail.

**One connector per wire engine, many services.** Aurora, RDS, Cloud SQL, AlloyDB and Azure Flexible Server all
speak PostgreSQL, so `SERVICES` in `config.py` maps each managed service onto an engine. Service-specific behaviour
(e.g. Synapse dedicated pools having no enforced FKs) is keyed off the service name.

**Canonical types, not mapping tables.** Instead of an N×N table of "SQL Server type X → PostgreSQL type Y",
each engine type is normalised once into a `Canon` (family, bits, precision, scale, length, Unicode, fixed, tz).
Compatibility is then decided generically: *can the target hold every value of the source?* This makes adding an
engine linear work, and it explains *why* a mapping is unsafe ("needs 10 integer digits; integer holds 9").

**Severity reflects business risk.**
`error` means data can be lost or loads will fail (truncation, rounding, missing table/PK/FK/unique, row-count gaps).
`warning` needs a human decision (missing index, relaxed NOT NULL, unconverted procedure, case-sensitivity change).
`info` is an expected, documented difference (bit → boolean, extra target table, identity re-seed reminder).
Data-warehouse targets downgrade PK/FK findings to `info`, because those constraints are not enforced there.

**Data checks push work down.** Row counts and column profiles are single aggregate queries per table, executed
by each database. Row sampling reads the first *N* primary keys from the source and fetches exactly those keys
from the target. It never depends on both engines sorting text the same way (collations differ).

**Cross-driver equality.** `values.py` makes `Decimal('10.500')` equal `10.5`, a SQL Server GUID string equal a
PostgreSQL `uuid`, `datetimeoffset` equal the same instant in UTC, `CHAR(10)` padding equal its trimmed value,
SQL Server `DATETIME` (3.33 ms resolution) equal the same instant at microsecond precision, and Oracle's `''`
equal `NULL`.

## Adding an engine

1. Add the services to `SERVICES` in `config.py`.
2. Add a normaliser to `types.py` (`_NORMALIZERS`) and a branch in `suggest_type`.
3. Implement a `Connector` subclass: `_connect`, `server_version`, `_tables`, `_columns`, and optionally
   `_indexes`, `_primary_keys`, `_foreign_keys`, `_checks`, `_code_objects`, plus quoting/placeholder/limit overrides.
4. Register it in `connectors/__init__.py`, add an extra in `pyproject.toml`, add type tests and an integration service.
