# Changelog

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
