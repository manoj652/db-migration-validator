# db-migration-validator (`migval`)

**Migration validation built for banks moving SQL Server and Oracle to AWS, Google Cloud and Azure.**

Core banking, cards, loans, payments and GL databases cannot be "mostly" migrated. `migval` connects to the
**SQL Server or Oracle source** and its **cloud target**, then proves what changed:

* **Schema:** tables, columns, type mappings, keys, constraints, indexes and code objects.
* **Money:** control totals per currency, branch or GL code, reconciled to the last decimal inside each database.
* **Data protection:** CVV or PIN data that must not exist, encryption lost on the way, card numbers in clear text.
* **Residency:** whether the target sits in an approved region.
* **Evidence:** signed, tamper-evident reports with a sign-off table for the change advisory board.

[![CI](https://github.com/manoj652/db-migration-validator/actions/workflows/ci.yml/badge.svg)](https://github.com/manoj652/db-migration-validator/actions/workflows/ci.yml)
[![Integration](https://github.com/manoj652/db-migration-validator/actions/workflows/integration.yml/badge.svg)](https://github.com/manoj652/db-migration-validator/actions/workflows/integration.yml)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

**[Live demo reports →](https://manoj652.github.io/db-migration-validator/)** · **[Banking guide →](docs/BANKING.md)**

![migval report for a core-banking migration: NOT READY, residency violation, sensitive-data inventory](docs/images/report-overview.png)

---

## Why banks need this

A migration that "ran successfully" can still contain all of these:

| What went wrong | Why nobody noticed | migval rule |
|---|---|---|
| `Balance decimal(19,4)` became `numeric(18,2)` | Loads succeed; every balance is silently rounded | `MV-TYPE-SCALE`, control totals break by currency |
| `Amount money` became `double precision` | Looks right in the UI; sums drift | `MV-TYPE-PRECISION` → **error** under banking policy |
| `BookingTs datetimeoffset` became `timestamp` | Offsets vanish; end-of-day cut-offs shift | `MV-TYPE-TZ` → **error** |
| Legacy `CVV2` column copied to the cloud | Nobody owns the old column | `MV-PCI-SAD-STORED` (PCI DSS 3.3.1) |
| Always Encrypted `NationalId` loaded as plain `varchar` | Encryption isn't part of the DDL scripts | `MV-ENCRYPTION-LOST` |
| Target cluster created in `us-east-1` | The default region in a template | `MV-RESIDENCY` |
| Audit trigger not converted | Triggers live outside table DDL | `MV-CODE-MISSING` → **error** |
| 10 transactions missing after CDC catch-up | Counts are checked once, before cut-over | `MV-ROWCOUNT`, `MV-RECON-MISMATCH` |

Every one of those is planted in the [demo](https://manoj652.github.io/db-migration-validator/), and `migval`
catches every one.

## What it checks

| | |
|---|---|
| **Structure** | Missing or extra tables and columns. Matching across case, CamelCase → snake_case and schema renames (`dbo` → `core`). |
| **Type mapping** | Narrowing, truncation, lost scale, money → float, lost time of day, dropped offsets, fractional seconds, Unicode loss. Each issue comes with a **recommended target type**. |
| **Integrity** | NOT NULL, defaults, identity/sequences, primary keys, foreign keys and ON DELETE rules, unique and regular indexes, CHECK constraints, and case-insensitive collations that turn case-sensitive. |
| **Code** | Views, procedures, functions, triggers, sequences, synonyms. Oracle packages are flagged as having no direct equivalent. |
| **Data** | Exact row counts. Column profiles (nulls, min/max/sum, lengths). Primary-key-matched row sampling compared value by value across drivers. |
| **Reconciliation** | Control totals: `COUNT(*)` and exact `SUM`s per currency, branch, product or GL code, computed in-database. |
| **Sensitive data** | Card, account, national-id and personal-data inventory. CVV/PIN detection. Always Encrypted / Oracle TDE column encryption checks. Masked values in every report. |
| **Residency** | Target region vs. an approved list (e.g. India-only, EU-only). |
| **Evidence** | `manifest.json` with SHA-256 of every report and snapshot, HMAC-signed, verifiable with `migval verify-evidence`. HTML sign-off table. |

Every finding has a severity (**error** = data loss, compliance breach or blocker; **warning** = needs a decision;
**info** = expected difference), a stable rule id, source and target values and a recommendation.
`policy: banking` raises integrity, money and audit rules to **error** ([details](docs/BANKING.md)).

## Supported endpoints

| Source | → | Target |
|---|---|---|
| **SQL Server** 2012+ (on-prem, VM, RDS, Azure SQL MI) | → | **AWS**: RDS / Aurora PostgreSQL, RDS / Aurora MySQL, RDS SQL Server, RDS Oracle, Redshift |
| **Oracle** 12.2+ (on-prem, Exadata, RDS) | → | **Google Cloud**: Cloud SQL (PostgreSQL / MySQL / SQL Server), AlloyDB, BigQuery |
| | → | **Azure**: Azure SQL Database & Managed Instance, Synapse, Azure Database for PostgreSQL / MySQL, Oracle Database@Azure |

## Try it in 30 seconds, no database needed

```bash
git clone https://github.com/manoj652/db-migration-validator && cd db-migration-validator
pip install -e .
migval diff examples/samples/sqlserver_corebanking.json examples/samples/aurora_postgres_corebanking.json \
       --snake-case --map dbo=core --policy banking --allowed-region ap-south-1 -o reports/demo
```

```text
sqlserver · CoreBanking  →  aurora-postgresql · corebanking
NOT READY  score 0/100   14 errors  4 warnings  8 info
  error   target                     Target region us-east-1 is outside the approved regions
  error   dbo.Cards.CVV2             Sensitive authentication data (card_security_code) stored in the target
  error   dbo.Cards.CardNumber       Column is encrypted at source but stored in clear text on the target
  error   dbo.Customers.NationalId   Column is encrypted at source but stored in clear text on the target
  error   dbo.Accounts.Balance       Scale cut from 4 to 2: values get rounded
  error   dbo.Transactions.Amount    Exact money stored as approximate double precision [banking policy]
  error   dbo.Transactions.BookingTs Time-zone offset is dropped by the target type [banking policy]
  ...
  evidence: reports/demo/manifest.json
```

The second sample, an Oracle loan book moved to AlloyDB in `asia-south1`, comes out **READY WITH WARNINGS**:
`examples/samples/oracle_loans.json` → `alloydb_loans.json`.

### Full live lab (Docker)

```bash
docker compose up -d                 # SQL Server 2022, Oracle 23ai Free, PostgreSQL 16
pip install -e ".[sqlserver,oracle,postgres]"
python scripts/seed_demo.py          # CoreBanking + LOANS sources, migrated targets with planted defects and drift
migval compare -c examples/configs/demo-sqlserver-to-postgres.yaml
migval compare -c examples/configs/demo-oracle-to-postgres.yaml
```

The live lab adds what a snapshot can't show: the ledger balance by currency **breaks** because of the 2-decimal
rounding, and transaction volume **breaks** because 10 rows were lost to CDC lag. The same lab runs in GitHub
Actions on every push ([integration.yml](.github/workflows/integration.yml)) against real SQL Server, Oracle and
PostgreSQL containers.

## Configuration

```yaml
project: "CoreBanking: SQL Server 2016 -> Aurora PostgreSQL 16"
policy: banking

source:
  engine: sqlserver
  host: cbs-sql-01.bank.local
  database: CoreBanking
  auth: windows                     # password | windows | aws_iam | gcp_adc | azure_ad
  options: {ApplicationIntent: ReadOnly}

target:
  platform: aws                     # aws | gcp | azure
  service: aurora-postgresql        # see `migval services`
  host: cbs.cluster-ro-abc.ap-south-1.rds.amazonaws.com
  database: corebanking
  username: migval_iam
  auth: aws_iam
  region: ap-south-1

mapping:
  schemas: {dbo: core}
  snake_case: true                  # CustomerId <-> customer_id

reconciliation:
  - name: Ledger balance by currency and branch
    table: dbo.Accounts
    group_by: [CurrencyCode, BranchCode]
    sum: [Balance, AvailableBalance]
  - name: Postings by GL code
    table: dbo.GLEntries
    group_by: [GLCode]
    sum: [DebitAmount, CreditAmount]

sensitive_data:
  mask: sensitive                   # sensitive | all | none
  columns: {"dbo.Customers.TaxRef": national_id}

residency:
  allowed_regions: [ap-south-1, ap-south-2]

evidence:
  signing_key_env: MIGVAL_SIGNING_KEY
  approvers: [Migration lead, Database administrator, Business owner, Risk & compliance]

report:
  formats: [html, json, md, junit]
  fail_on: error
```

`migval init --source oracle --target gcp/alloydb` writes a starter file like this one. Secrets only ever come from
`${ENV_VARS}` or password-less cloud auth. See [docs/permissions.md](docs/permissions.md) for read-only grants per
engine. More examples are in [examples/configs](examples/configs).

## Commands

| Command | Purpose |
|---|---|
| `migval init` | Banking-ready starter config for any source → platform/service |
| `migval test-connection` | Connect to both ends, print versions |
| `migval compare` | Full validation: schema, data, control totals, sensitive data, residency; reports, evidence, CI exit code |
| `migval diff a.json b.json` | Offline compare of two schema snapshots (e.g. captured inside a locked-down network) |
| `migval snapshot --side source` | Save one side's schema as JSON |
| `migval verify-evidence reports/` | Check reports and snapshots against the (signed) manifest |
| `migval services` / `migval rules` | Supported endpoints / every rule id with its severity |

## Reports

* **HTML**: verdict, readiness score, residency, control totals, sensitive-data inventory, table matrix,
  filterable findings and a sign-off table. Self-contained, printable.
* **JSON**: everything, for dashboards and GRC tooling.
* **Markdown**: for PRs, wikis and the CI job summary.
* **JUnit XML**: one test case per table, so Azure DevOps, GitHub Actions, GitLab and Jenkins gate releases natively.
* **manifest.json**: SHA-256 of every file, redacted config, operator, HMAC signature.

![Findings: residency, PCI, encryption loss and banking-policy escalations first](docs/images/report-findings.png)

## Use in a pipeline

```yaml
- run: pip install "db-migration-validator[sqlserver,postgres,aws]"
- run: migval compare -c migval.yaml --format html,junit
  env:
    MIGVAL_SIGNING_KEY: ${{ secrets.MIGVAL_SIGNING_KEY }}
- uses: mikepenz/action-junit-report@v4
  if: always()
  with: { report_paths: reports/junit.xml }
- uses: actions/upload-artifact@v4          # keep the evidence pack with the change record
  if: always()
  with: { name: migration-evidence, path: reports/ }
```

## How it works

```mermaid
flowchart LR
  S[(SQL Server / Oracle)] -->|catalog| CS[Connector]
  T[(AWS / GCP / Azure)] -->|catalog| CT[Connector]
  CS --> SS[Snapshot]
  CT --> ST[Snapshot]
  SS & ST --> M[Name matcher]
  M --> SC[Schema & type rules]
  M --> G[Sensitive data · residency]
  M --> DC[Counts · profiles · samples]
  M --> RC[Control totals]
  S -. aggregate SQL .-> DC & RC
  T -. aggregate SQL .-> DC & RC
  SC & G & DC & RC --> P[Banking policy] --> O[HTML · JSON · MD · JUnit · signed manifest]
```

* **Connectors** read each engine's system catalog (`sys.*`, `ALL_*`, `pg_catalog`, `information_schema`) into
  an engine-neutral snapshot, including column-level encryption.
* **Type rules** normalise over 100 vendor types into canonical families and decide whether the target can hold
  *every* value of the source.
* **Data checks** push aggregates into each database. Only sampled rows travel, and sensitive values are masked
  before they reach a report. Values are normalised across drivers: Decimal vs float, GUID casing, UTC offsets,
  CHAR padding, SQL Server `DATETIME` rounding, Oracle `''` = `NULL`.

More: [docs/BANKING.md](docs/BANKING.md) · [docs/architecture.md](docs/architecture.md) · [docs/rules.md](docs/rules.md)

## Where it fits

Cloud migration services validate data inside their own pipeline. `migval` is **vendor-neutral and
evidence-first**. It judges the target you actually built, whichever tool loaded it (AWS DMS, Azure DMS, Google
Database Migration Service, GoldenGate, SSIS, ora2pg, Debezium or custom ETL), and leaves a verifiable audit trail.
It does not make a migration compliant; it produces the evidence your risk and audit teams ask for.

## Development

```bash
pip install -e ".[dev]"
pytest                                   # 150+ tests, no database needed
ruff check . && ruff format --check .
MIGVAL_IT=1 pytest tests/integration     # with docker compose up -d + scripts/seed_demo.py
```

Roadmap: Db2 / Sybase sources · Snowflake and Synapse serverless targets · chunked full-table hash diff ·
DDL fix-script generation · PDF export of the sign-off report · trend view across runs.

## About

Built by **Manoj**. I work on SQL Server and Oracle migrations to AWS, Google Cloud and Azure: assessment, schema
conversion, data movement, reconciliation and cut-over, with the controls regulated institutions need.
**Open to database-migration and data-platform roles and contracts, especially in banking and financial
services:** [GitHub](https://github.com/manoj652)

MIT licensed. See [LICENSE](LICENSE).
