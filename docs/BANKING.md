# Using migval in a bank's migration programme

Banks moving core banking, cards, loans, payments or GL databases from SQL Server or Oracle to AWS, Google Cloud
or Azure are asked the same questions by their change boards, internal audit and regulators:

1. **Is every row there, and does the money still add up to the last paisa / cent?**
2. **Did any customer, card or account data become less protected on the way?**
3. **Is the data stored where we are allowed to store it?**
4. **Can you prove it, in a form an auditor can check later?**

`policy: banking` turns `migval` into a tool that answers those four questions on every run.

## What the banking policy changes

| Area | Standard policy | `policy: banking` |
|---|---|---|
| Column profiles (null counts, min / max / sum) | off | **on** |
| Row sampling (PK-matched, value by value) | off | **500 rows per table** |
| Row-count tolerance | configurable | **forced to 0** |
| Money stored as float, unbounded or range-risky (`MV-TYPE-PRECISION/UNBOUNDED/RANGE/LOSSY` on monetary columns) | warning | **error** |
| NOT NULL relaxed, CHECK constraint missing, identity lost | warning | **error** |
| Time-zone offset dropped (booking / value timestamps) | warning | **error** |
| ON DELETE rule changed, case-insensitive → case-sensitive collation | warning | **error** |
| Trigger not migrated (audit trails, posting rules) | warning | **error** |
| A data check that could not run | warning | **error** |

Monetary columns are recognised by type (`money`, `smallmoney`) and by name (`amount`, `balance`, `principal`,
`interest`, `fee`, `emi`, `debit`, `credit`, `exposure`, `rate` ...). Every escalated finding says so in its
message, so a reviewer can see *why* it is blocking.

## Control totals (reconciliation)

Row counts prove completeness. They do not prove that balances still add up. Define control totals the way your
finance and reconciliation teams already think about them:

```yaml
reconciliation:
  - name: Ledger balance by currency and branch
    table: dbo.Accounts
    group_by: [CurrencyCode, BranchCode]
    sum: [Balance, AvailableBalance]
  - name: Today's postings by GL code
    table: dbo.GLEntries
    group_by: [GLCode]
    sum: [DebitAmount, CreditAmount]
    where: "PostingDate >= '2026-11-30'"        # portable SQL, or use source_where / target_where
  - name: Cards by status
    table: dbo.Cards
    group_by: [CardStatus]                       # COUNT(*) only
```

Each control runs as **one aggregate query per side, inside the database**. No customer rows leave either
database. Results are compared exactly as decimals (`tolerance: "0"` by default), group by group. A break shows
the group, the count difference and the amount difference:

```
error  dbo.Accounts  Ledger balance by currency: [CurrencyCode=INR] differs by Balance -0.0600
```

## Sensitive data

`migval` classifies columns by name (and by manual tags in `sensitive_data.columns`):

| Category | Examples | Checks |
|---|---|---|
| **PCI-SAD** | `CVV2`, `CVC`, `PinBlock`, `Track2` | Must not exist in source **or** target after authorisation: `MV-PCI-SAD-STORED` (error) |
| **PCI** | `CardNumber`, `PAN` | Encrypted at source but clear on target: `MV-ENCRYPTION-LOST` (error). Clear text on target: `MV-PCI-PAN-CLEAR` (warning) |
| **FINANCIAL** | `AccountNumber`, `IBAN` | Inventory, masking |
| **PII** | `NationalId`, `SSN`, `Aadhaar`, `PAN_NUMBER`, `DateOfBirth`, `Email`, `Mobile`, names | Encryption loss, inventory, masking |
| **SECRET** | `PasswordHash`, `ApiKey` | Inventory, masking |

Column-level encryption is read from the catalog: SQL Server **Always Encrypted** (2016+) and Oracle **TDE column
encryption** (`ALL_ENCRYPTED_COLUMNS`). Values of sensitive columns that appear in a report (sampled rows,
min / max, primary keys) are masked to the last 4 characters plus a short hash, so equal values still look
equal. Use `sensitive_data.mask: all` to mask every value.

Name-based classification is a safety net, not a data-discovery product. Tag anything it misses.

## Data residency

```yaml
residency:
  allowed_regions: [ap-south-1, ap-south-2]      # India; or [eu-central-1, eu-west-1], [asia-south1], [centralindia] ...
```

The target region is taken from `target.region`, or from the endpoint host name where the cloud embeds it
(Amazon RDS / Aurora / Redshift), or from the BigQuery location. Outside the list → `MV-RESIDENCY` (error).
Unknown → `MV-RESIDENCY-UNKNOWN` (warning).

## Evidence pack

Every `migval compare` / `migval diff` writes `manifest.json` next to the reports:

* run id, timestamp, tool version, OS user and host (turn off with `evidence.record_operator: false`). A user id
  that has no name, as in many containers, is recorded as `uid-10001`
* the configuration **with every secret redacted**, and its SHA-256
* source / target engine, version, region
* verdict, counts and readiness score
* SHA-256 of every report and both schema snapshots
* an **HMAC-SHA256 signature** of all of the above when `MIGVAL_SIGNING_KEY` is set (keep the key in your vault)

```bash
migval verify-evidence reports/      # ✔ evidence intact  /  ✘ modified file: report.html
```

The HTML report ends with a **sign-off table** (Migration lead, DBA, business owner, risk & compliance by
default; change it with `evidence.approvers`), so the printed or PDF report can go straight to the change
advisory board.

## How the checks map to common control frameworks

`migval` does not make a migration compliant. It produces **repeatable evidence** that the controls below were
tested. Your compliance team decides what is sufficient.

| Framework | Expectation (paraphrased) | migval evidence |
|---|---|---|
| **BCBS 239** (risk data aggregation) | Risk data is accurate, complete and reconciled (Principles 3 & 4) | Exact row counts, control totals per currency / branch / GL, column profiles, PK-matched sampling |
| **PCI DSS v4.0** | No sensitive authentication data after authorisation (Req. 3.3.1). PAN masked when displayed (3.4.1) and unreadable at rest (3.5.1) | `MV-PCI-SAD-STORED`, `MV-ENCRYPTION-LOST`, `MV-PCI-PAN-CLEAR`, masked reports |
| **SOX ITGC / change management** | Changes are tested and approved before production | JUnit gate in CI, evidence manifest, sign-off table |
| **RBI** (India): storage of payment system data, IT outsourcing directions | Payment data stored only in India; due diligence and controls over outsourced IT | `residency.allowed_regions`, evidence pack |
| **EU DORA** | ICT change and data-integrity controls, testing evidence | Signed evidence per run, stricter banking severities |
| **GDPR / India DPDP Act 2023** | Know where personal data is, and protect it | Sensitive-data inventory, masking, encryption-loss detection |

## A typical cut-over runbook

| When | Command | Gate |
|---|---|---|
| After each schema deployment | `migval compare --schema-only` | no errors |
| After the full load | `migval compare` (counts, profiles, sampling, control totals) | no errors |
| During CDC / dual-run, daily | `migval compare` with a `where` on today's postings | control totals reconcile |
| Cut-over sign-off | `migval compare --fail-on warning`, then `migval verify-evidence` | zero warnings, signed manifest, sign-off table completed |
