# Changelog

## Unreleased

* Fixed: under a user id that has no name, as in a container started with `docker run --user 10001`, `compare`,
  `diff` and `agent` crashed before writing `manifest.json`, and an approval crashed before it was recorded. The
  evidence and the approval now record the id, as `uid-10001`.

## 0.3.0 (2026-12-02): agent mode

* `migval agent`: an LLM migration agent (Claude through the Anthropic SDK, or `--offline` with a scripted model)
  that runs migval through eight typed, pydantic-validated, allow-listed tools: `run_compare`, `snapshot`,
  `reconcile`, `read_findings`, `explain_rule`, `draft_fix_ddl`, `draft_ticket`, `revalidate`.
* Deterministic business-risk triage: P1 regulatory (residency, PCI, encryption), P2 money / data loss,
  P3 integrity, P4 audit / operations. Stable finding ids (`F-…`).
* Fix DDL proposals for PostgreSQL, SQL Server and MySQL targets (type / scale / time zone, NOT NULL, FK, unique,
  PK, CHECK, identity + re-seed, missing table / column, CVV removal) with pre-checks and rollback, written to
  `reports/fixes/`; Jira-style tickets in `reports/tickets/`.
* Simulated re-validation: proposed fixes applied to a copy of the target snapshot; every new finding is traced
  to the fix that caused it.
* Maker-checker: `migval agent apply --approve FIX-… --approver NAME`, hash-checked proposals,
  `--confirm-destructive`, dry run by default; `--execute` runs pre-checks, then one transaction.
* Hash-chained, scrubbed audit log `reports/agent_audit.jsonl` for every model call, tool call, approval and
  execution; `migval agent audit`. Agent outputs are in the evidence manifest, which is re-attested after
  approvals. Manifest paths are now relative to the report folder.
* Automation: `--watch`, `--fail-on p1|error`, `--issue-out`, and a nightly GitHub Actions example that opens a
  triage issue.
* Eval suite (`tests/evals/`): priority, fix DDL, re-validation and safety scores over the CoreBanking and Loans
  samples, planted sensitive values and a red-team script; runs in CI with the mock model.
* New optional extra: `db-migration-validator[agent]`.

## 0.2.0 (2026-12-02): built for banks

* `policy: banking`: exact data checks by default; money, integrity, time-zone, collation and audit-trigger
  findings raised to error.
* Control-total reconciliation: `COUNT(*)` and exact `SUM`s per group (currency, branch, GL code), computed
  in-database and compared to the last decimal.
* Sensitive data: card / account / national-id / personal-data inventory; CVV and PIN detection (PCI DSS 3.3.1);
  column encryption captured from SQL Server Always Encrypted and Oracle TDE, with encryption-loss detection;
  masked values in all reports.
* Data residency: target region from config, AWS endpoint host names or BigQuery location, checked against
  `residency.allowed_regions`.
* Evidence pack: `manifest.json` with SHA-256 of reports and snapshots, redacted config, operator, optional
  HMAC-SHA256 signature; `migval verify-evidence`; HTML sign-off table.
* Demos rebuilt as banking migrations: CoreBanking (SQL Server → Aurora) and a loan book (Oracle → AlloyDB),
  offline samples and live Docker / CI lab with planted defects and data drift.
* HTML report is now always HTML-escaped.

## 0.1.0 (2026-12-01)

First release.

* Sources: SQL Server, Oracle. Targets: AWS (RDS/Aurora PostgreSQL & MySQL, RDS SQL Server/Oracle, Redshift),
  Google Cloud (Cloud SQL, AlloyDB, BigQuery), Azure (SQL Database, Managed Instance, Synapse, PostgreSQL/MySQL
  Flexible Server).
* Schema checks: tables, columns, cross-dialect type compatibility with suggested target types, nullability,
  defaults, identity, PK/FK/unique/index, CHECK constraints, collation case-sensitivity, code objects.
* Data checks: exact row counts with tolerance, column profiles, primary-key-matched row sampling.
* Reports: HTML, JSON, Markdown, JUnit XML; CI exit codes; schema snapshots and offline `diff`.
* Password-less auth: Windows, Entra ID, AWS IAM, GCP ADC.
