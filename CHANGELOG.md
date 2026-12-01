# Changelog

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
