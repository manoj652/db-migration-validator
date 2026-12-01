# Project brief

The refined requirement this project was built from.

> Build **db-migration-validator**, an open-source, production-quality CLI that validates heterogeneous database
> migrations from **SQL Server or Oracle** (on-prem or cloud-hosted) to managed targets on **AWS** (RDS / Aurora
> PostgreSQL & MySQL, RDS SQL Server / Oracle, Redshift), **Google Cloud** (Cloud SQL, AlloyDB, BigQuery) and
> **Azure** (Azure SQL Database / Managed Instance, Synapse, Azure Database for PostgreSQL / MySQL).
>
> **Input:** a YAML config with source and target connection details (host, port, database, credentials via
> environment variables or password-less cloud auth: Windows, Entra ID, AWS IAM, GCP ADC), scope filters, and
> name mappings (schema renames, case, CamelCase → snake_case, explicit table/column overrides).
>
> **Schema validation:** tables, columns, data-type compatibility across dialects (narrowing, truncation, scale,
> precision, time zone, fractional seconds, Unicode), nullability, defaults, identity/sequences, primary, foreign
> and unique keys, indexes, check constraints, collation behaviour, and code objects (views, procedures, functions,
> triggers, sequences, synonyms, packages).
>
> **Data validation:** exact row counts with tolerance, per-column profiles (nulls, min, max, sum, lengths) and
> primary-key-matched row sampling with cross-driver value normalisation.
>
> **Output:** severity-ranked findings with stable rule ids and remediation advice; HTML report for stakeholders,
> JSON for automation, Markdown for PRs, JUnit XML and exit codes for CI gates; saved schema snapshots for audit and
> offline comparison.
>
> **Built for banks (v0.2):** the primary users are banks and the consultancies that migrate them. Add a
> `banking` policy (money, integrity and audit rules become blockers), control-total reconciliation per
> currency / branch / GL code, sensitive-data controls (CVV/PIN detection, Always Encrypted / TDE encryption-loss
> detection, masked report values), data-residency checks against approved regions, and a signed, verifiable
> evidence pack with a sign-off table for the change advisory board.
>
> **Engineering bar:** typed Python 3.10+, pluggable connectors, unit tests that need no database, integration tests
> against real SQL Server / Oracle / PostgreSQL containers in GitHub Actions, a Docker lab with seeded demo data
> and planted defects, least-privilege docs, and a README that a hiring manager can evaluate in two minutes.
