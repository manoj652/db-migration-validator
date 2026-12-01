# db-migration-validator (`migval`)

**Prove a database migration is complete and correct before cut-over.**
`migval` connects to a **SQL Server or Oracle source** and its migrated **AWS, Google Cloud or Azure target**, then compares
schema, type mappings, constraints, indexes, code objects and the data itself, and writes a report your DBA,
your project manager and your CI pipeline can all read.

[![CI](https://github.com/YOUR_GITHUB_USER/db-migration-validator/actions/workflows/ci.yml/badge.svg)](https://github.com/YOUR_GITHUB_USER/db-migration-validator/actions/workflows/ci.yml)
[![Integration](https://github.com/YOUR_GITHUB_USER/db-migration-validator/actions/workflows/integration.yml/badge.svg)](https://github.com/YOUR_GITHUB_USER/db-migration-validator/actions/workflows/integration.yml)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

**[Live demo reports →](https://YOUR_GITHUB_USER.github.io/db-migration-validator/)**

![migval HTML report: verdict, readiness score, findings by category, code objects and table matrix](docs/images/report-overview.png)

---

## Why

Migrations rarely fail loudly. They fail as a `nvarchar(320)` that became `varchar(255)`, a `money` column rounded to
2 decimals, an Oracle `DATE` whose time of day vanished in a PostgreSQL `date`, a unique index nobody recreated, or
10 rows lost to CDC lag. Each of these passes a smoke test and turns into a production incident weeks later.

`migval` turns the "is the target right?" question into a repeatable, auditable check:

| | What it catches |
|---|---|
| **Structure** | missing / extra tables and columns, CamelCase → snake_case and schema renames (`dbo` → `public`) |
| **Type mapping** | narrowing (`bigint` → `integer`), truncation (`nvarchar(320)` → `varchar(255)`), lost scale (`money` → `numeric(12,2)`), lost time of day, dropped time zones, fractional-second truncation, Unicode → non-Unicode, exact → approximate numerics, with a **recommended target type** for every issue |
| **Rules & keys** | nullability relaxed or tightened, defaults (normalised across dialects: `getdate()` ≡ `now()` ≡ `SYSDATE`), identity → identity/sequence, primary keys, foreign keys and ON DELETE actions, unique and regular indexes, CHECK constraints |
| **Behaviour** | case-insensitive SQL Server collations that silently become case-sensitive on PostgreSQL |
| **Code** | views, procedures, functions, triggers, sequences, synonyms, Oracle packages (flags the ones with no direct equivalent) |
| **Data** | exact row counts (with tolerance), column profiles (null counts, min / max / sum, string lengths) and **primary-key-matched row sampling** compared value by value across drivers |

Every finding has a severity (**error** = data loss or blocker, **warning** = needs a decision, **info** = expected
difference), a stable rule id (`MV-TYPE-LENGTH` ...), the source and target values and a recommendation.

## Supported endpoints

| Source | → | Target |
|---|---|---|
| **SQL Server** 2012+ (on-prem, VM, RDS, Azure SQL MI) | → | **AWS**: RDS / Aurora PostgreSQL, RDS / Aurora MySQL, RDS MariaDB, RDS SQL Server, RDS Oracle, Redshift (+ Serverless) |
| **Oracle** 12.2+ (on-prem, Exadata, RDS) | → | **Google Cloud**: Cloud SQL (PostgreSQL / MySQL / SQL Server), AlloyDB, BigQuery |
| | → | **Azure**: Azure SQL Database, Azure SQL Managed Instance, Synapse dedicated pool, Azure Database for PostgreSQL / MySQL Flexible Server, Oracle Database@Azure |

Run `migval services` for the full list. Each cloud service maps onto one of six wire engines (SQL Server, Oracle,
PostgreSQL, MySQL, Redshift, BigQuery), and the comparison engine is dialect-neutral, so any source/target pair works.

## Quick start

```bash
pip install "db-migration-validator[sqlserver,postgres]"   # extras: sqlserver oracle postgres mysql bigquery aws | all

migval init --source sqlserver --target aws/aurora-postgresql   # writes migval.yaml
export SRC_PASSWORD=... TGT_PASSWORD=...                       # secrets come from env vars, never the YAML
migval test-connection
migval compare                                                  # -> reports/report.html, report.json, ...
```

### Try it in 30 seconds, no database needed

Sample snapshots of two realistic migrations ship with the repo, each with typical defects planted:

```bash
git clone https://github.com/YOUR_GITHUB_USER/db-migration-validator && cd db-migration-validator
pip install -e .
migval diff examples/samples/sqlserver_salesdb.json examples/samples/aurora_postgres_salesdb.json \
       --snake-case --map dbo=public -o reports/demo
```

```text
sqlserver · SalesDB  →  aurora-postgresql · salesdb
NOT READY  score 16/100   6 errors  12 warnings  8 info
  error   dbo.Customers.Email     Length cut from 320 to 255
  error   dbo.Orders.OrderDate    datetime carries a time of day; date drops it
  error   dbo.Orders.OrderTotal   Scale cut from 4 to 2: values get rounded
  error   dbo.Orders              Foreign key missing in target: FK_Orders_Shippers (ShipperID) -> dbo.Shippers
  error   dbo.Products            Unique index/constraint missing in target: UX_Products_Sku (Sku)
  error   dbo.AuditLog            Table missing in target
  warning dbo.Employees           1 check constraint(s) missing in target
  ...
```

### Full live lab (Docker)

```bash
docker compose up -d                 # SQL Server 2022, Oracle 23ai Free, PostgreSQL 16
pip install -e ".[sqlserver,oracle,postgres]"
python scripts/seed_demo.py          # SalesDB + HR sources, migrated targets with planted defects
migval compare -c examples/configs/demo-sqlserver-to-postgres.yaml
migval compare -c examples/configs/demo-oracle-to-postgres.yaml
```

The same lab runs in GitHub Actions on every push ([integration.yml](.github/workflows/integration.yml)), so the
SQL Server, Oracle and PostgreSQL catalog queries are tested against real engines, not mocks.

## Configuration

```yaml
project: "ERP: SQL Server 2016 -> Aurora PostgreSQL 16"

source:
  engine: sqlserver                 # sqlserver | oracle
  host: sql-prod-01.corp.local
  database: ERP
  username: migval_reader
  password: ${SRC_PASSWORD}         # ${VAR} or ${VAR:-default}, resolved from the environment

target:
  platform: aws                     # aws | gcp | azure
  service: aurora-postgresql        # see `migval services`
  host: erp.cluster-ro-abc.eu-west-1.rds.amazonaws.com
  database: erp
  username: migval_iam
  auth: aws_iam                     # password | windows | aws_iam | gcp_adc | azure_ad
  region: eu-west-1

scope:
  schemas: [dbo, finance]
  exclude_tables: ["*_bak", "tmp_*"]

mapping:
  schemas: {dbo: erp}
  snake_case: true                  # OrderDate <-> order_date
  tables:  {"dbo.tblCust": "erp.customer"}
  columns: {"dbo.Orders.CustID": "customer_id"}

checks:
  row_counts: true
  row_count_tolerance_pct: 0
  column_profile: true              # aggregates run inside each database; no data is exported
  sample_rows: 1000                 # PK-matched, value-by-value
  parallelism: 8
  ignore_rules: [MV-DEFAULT-DIFF]
  ignore_objects: ["dbo.audit_*"]

report:
  formats: [html, json, md, junit]
  output_dir: reports
  fail_on: error                    # exit code 1 when errors exist (error | warning | never)
```

More examples: [Aurora with IAM](examples/configs/sqlserver-to-aurora-postgresql.yaml) ·
[AlloyDB with IAM](examples/configs/oracle-to-alloydb.yaml) · [Azure SQL with Entra ID](examples/configs/sqlserver-to-azure-sql.yaml) ·
[BigQuery](examples/configs/oracle-to-bigquery.yaml) · [Redshift](examples/configs/sqlserver-to-redshift.yaml)

### Authentication

| `auth` | Works with | How |
|---|---|---|
| `password` | everything | `password: ${ENV_VAR}` |
| `windows` | SQL Server | Integrated / Kerberos (`Trusted_Connection`) |
| `azure_ad` | Azure SQL, MI, Synapse, Azure PostgreSQL / MySQL | Entra ID via ODBC `Authentication=` or `DefaultAzureCredential` |
| `aws_iam` | RDS / Aurora PostgreSQL & MySQL, Redshift | `generate_db_auth_token` / `GetClusterCredentials` |
| `gcp_adc` | Cloud SQL / AlloyDB IAM users, BigQuery | Application Default Credentials |

`migval` only reads catalogs and runs `SELECT`s. See [docs/permissions.md](docs/permissions.md) for least-privilege grants per engine.

## Commands

| Command | Purpose |
|---|---|
| `migval init` | Starter config for any source → platform/service |
| `migval test-connection` | Connect to both ends, print versions |
| `migval compare` | Full validation: schema + data, all reports, CI exit code |
| `migval snapshot --side source` | Save one side's schema to JSON (audit trail, or compare later) |
| `migval diff a.json b.json` | Offline compare of two snapshots, no database access |
| `migval services` / `migval rules` | Supported endpoints / every rule id with its severity |

## Reports

* **HTML**: a self-contained page with verdict, readiness score, category breakdown, table matrix and a
  filterable findings list. Email it or attach it to the change ticket.
* **JSON**: everything, for dashboards or your own tooling.
* **Markdown**: paste into a PR or wiki. CI writes it to the job summary.
* **JUnit XML**: one test case per table, so GitHub Actions, Azure DevOps, GitLab and Jenkins show failures natively.
* `source_snapshot.json` / `target_snapshot.json`: the exact catalog state each run was judged on.

![Findings list with severities, recommendations and rule ids](docs/images/report-findings.png)

## Use in a pipeline

```yaml
# .github/workflows/validate-migration.yml
- run: pip install "db-migration-validator[sqlserver,postgres,aws]"
- run: migval compare -c migval.yaml --format html,junit
  env: { SRC_PASSWORD: "${{ secrets.SRC_PASSWORD }}" }
- uses: mikepenz/action-junit-report@v4
  if: always()
  with: { report_paths: reports/junit.xml }
```

Typical gates: run `--schema-only` after every DDL deployment, run full data checks after each load or CDC catch-up,
and use `fail_on: warning` for the final cut-over sign-off.

## How it works

```mermaid
flowchart LR
  S[(SQL Server / Oracle)] -->|catalog queries| CS[Connector]
  T[(AWS / GCP / Azure target)] -->|catalog queries| CT[Connector]
  CS --> SS[Snapshot JSON]
  CT --> ST[Snapshot JSON]
  SS & ST --> M[Name matcher<br/>case · snake_case · schema map]
  M --> SC[Schema comparator<br/>types · keys · indexes · code]
  M --> DC[Data comparator<br/>counts · profiles · PK samples]
  S -. SELECT .-> DC
  T -. SELECT .-> DC
  SC & DC --> R[Findings + rule ids] --> O[HTML · JSON · MD · JUnit · exit code]
```

* **Connectors** ([src/migval/connectors](src/migval/connectors)) read each engine's system catalog
  (`sys.*`, `ALL_*`, `pg_catalog`, `information_schema`, `INFORMATION_SCHEMA` in BigQuery) into an engine-neutral
  [`Snapshot`](src/migval/models.py).
* **Type normalisation** ([types.py](src/migval/types.py)) maps over 100 vendor types onto canonical families with size,
  precision, scale, time zone and Unicode, then decides whether the target can hold *every* value of the source.
* **Data checks** push aggregates down into each database, and only sampled rows travel. Values are normalised
  across drivers (Decimal vs float, GUID casing, UTC offsets, CHAR padding, SQL Server `DATETIME` 3 ms rounding,
  Oracle `''` = `NULL`).

More detail: [docs/architecture.md](docs/architecture.md) · every rule: [docs/rules.md](docs/rules.md)

## Where it fits

Cloud migration services validate data inside their own pipeline. `migval` is vendor-neutral and **schema-first**:
it judges the target you actually built, whichever tool loaded it (AWS DMS, Azure DMS, Database Migration Service,
SSIS, ora2pg, Debezium, custom ETL). It runs from a laptop or CI and leaves an audit trail.

## Development

```bash
pip install -e ".[dev]"
pytest                 # 110+ unit tests, no database needed
ruff check . && ruff format --check .
MIGVAL_IT=1 pytest tests/integration   # with `docker compose up -d` + scripts/seed_demo.py
```

Roadmap: Snowflake and Azure Synapse serverless targets · DB2 / Sybase sources · full-table hash diff with
chunked bisection · DDL fix-script generation · HTML trend view across runs.

## About

Built by **Manoj** to show how I approach database migrations: plan the mapping, automate the evidence, sign off on facts.
I work on SQL Server and Oracle migrations to AWS, Google Cloud and Azure: assessment, schema conversion,
data movement, validation and cut-over.
**Open to migration and data-platform roles and contracts:** [LinkedIn](https://www.linkedin.com/in/YOUR_LINKEDIN/) ·
[GitHub](https://github.com/YOUR_GITHUB_USER)

MIT licensed. See [LICENSE](LICENSE).
