# Rolling migval out with a customer

For the engineer who works alongside the customer's migration team. It covers what to ask first, what access to
request, how the work moves from a first look to cut-over, and what to hand over. The checks themselves are explained
in [BANKING.md](BANKING.md).

## 1. Ask these before you configure anything

| Question | Why it matters | Where the answer goes |
|---|---|---|
| Which databases are moving, to which service and region? | A wrong region can't be fixed after the load. | `target`, `residency.allowed_regions` |
| Which totals does finance already reconcile? | Their own numbers are the test they will believe. | `reconciliation` |
| Which columns hold card, PIN or national-id data, and which are encrypted today? | `migval` recognises columns by name, so it misses unusual names. | `sensitive_data.columns` |
| What loads the data, and does change capture keep running after the full load? | It decides when a row count can be trusted. | When you run `migval compare` |
| Are schemas, tables or columns being renamed? | An unmapped rename shows up as a missing column. | `mapping` |
| Can one machine reach both databases? | If not, work from snapshots. | `migval snapshot` on each side, then `migval diff` |
| Who decides go or no-go, and what do they need to see? | The sign-off table should be agreed before the first report. | `evidence.approvers` |

Then write down what "done" means with the person who signs. For example: no errors, every control total equal, and
signed evidence filed with the change record.

## 2. Ask for the least access that works

- **A read-only login on each side.** [permissions.md](permissions.md) has the grants for each engine.
- **A readable secondary for the source,** if there is one, so the checks don't add load to production.
- **A place the customer controls for the signing key,** such as their vault.

Validation only reads. The one command that changes a database is `migval agent apply --execute`, and it runs only a
fix that a named person has approved. Leave it out of a first rollout: the customer's DBA can review the generated SQL
file and run it their own way.

## 3. Work in stages

| Stage | What you do | Done when |
|---|---|---|
| **First look** | The customer runs `migval snapshot` on each side. You run `migval diff` on the two files. | The team has gone through the top findings and agrees which are real. |
| **Rehearsal load** | `migval compare` with the customer's control totals. | Every error is fixed, or has an owner and a date. |
| **Dual run** | `migval compare` every day, with a `where` on that day's postings. | The totals match for as many days as the customer asked for. |
| **Cut-over** | `migval compare --fail-on warning`, then `migval verify-evidence`. | No warnings, evidence intact, sign-off table complete. |

A snapshot holds names, types, row estimates and a hash of each view or procedure. It holds no customer rows, but
table and column names can still be sensitive, so ask how the customer wants the files sent.

## 4. What goes wrong, and what to do

| You see | Likely cause | Do this |
|---|---|---|
| A few rows short after the full load (`MV-ROWCOUNT`) | Change capture hasn't caught up. | Run it again when replication lag is zero. A gap that stays is lost data: stop and find the rows. |
| Totals off by small decimals (`MV-RECON-MISMATCH` with `MV-TYPE-SCALE`) | The target column keeps fewer decimals. | Fix the column type and reload. Don't raise the tolerance to make it pass. |
| A control total that didn't run (`MV-RECON-ERROR`) | A missing grant or an unmapped rename. | Fix the grant or the mapping. "Didn't run" is not a pass. |
| Missing columns almost everywhere | Renames aren't mapped yet. | Set `mapping.schemas` and `mapping.snake_case` before you read anything else. |
| Case-sensitivity warnings (`MV-COLLATION-CI`) | The source ignored upper and lower case. The target doesn't. | Decide column by column with the application team, before cut-over. |
| `MV-RESIDENCY` | The target is outside the approved regions. | Stop the load. This needs a new target, not a setting. |

## 5. Hand it over

The customer's team should be able to run this without you. Leave them:

- the YAML config in their own repository, with secrets in their vault;
- a pipeline job that publishes the JUnit results and keeps the evidence folder ([example](../README.md#use-in-a-pipeline));
- a named owner for the job and for the signing key;
- the list of accepted warnings, with who accepted each one and why;
- the steps to remove it: drop the two read-only logins and delete the job.

## What has been tested

CI runs `migval` against live SQL Server 2022, Oracle 23ai Free and PostgreSQL 16 databases with planted defects.
MySQL, BigQuery and Redshift aren't part of those live tests, so do a trial run on the customer's engine before you
promise a date.
