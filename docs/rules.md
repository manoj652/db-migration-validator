# Rule catalogue

Generated from `src/migval/rules.py` (`python scripts/gen_rules_doc.py`). Suppress any rule with
`checks.ignore_rules` (wildcards allowed, e.g. `MV-DEFAULT-*`).

## Tables & columns

| Rule | Default severity | Meaning |
|---|---|---|
| `MV-TBL-MISSING` | error | Source table has no counterpart in the target |
| `MV-TBL-EXTRA` | info | Table exists only in the target |
| `MV-SCHEMA-AUTOMAP` | info | One schema on each side, so they were paired automatically |
| `MV-COL-MISSING` | error | Source column has no counterpart in the target |
| `MV-COL-EXTRA` | info | Column exists only in the target |
| `MV-COL-EXTRA-NOTNULL` | warning | Target-only column is NOT NULL without a default, so loads fail |
| `MV-COLLATION-CI` | warning | Case-insensitive SQL Server collation migrated to a case-sensitive target |

## Data types

| Rule | Default severity | Meaning |
|---|---|---|
| `MV-TYPE-NARROW` | error | Target numeric type is smaller than the source and values can overflow |
| `MV-TYPE-SCALE` | error | Target keeps fewer decimal places and values are rounded |
| `MV-TYPE-LENGTH` | error | Target string or binary is shorter than the source and values are truncated |
| `MV-TYPE-UNICODE` | warning | Unicode text stored in a non-Unicode type |
| `MV-TYPE-PRECISION` | warning | Exact and approximate numerics mixed, or a float was narrowed |
| `MV-TYPE-UNBOUNDED` | warning | Unconstrained NUMBER/NUMERIC mapped to a bounded type, so profile the data |
| `MV-TYPE-RANGE` | warning | Top of the source precision exceeds the target integer range |
| `MV-TYPE-TZ` | warning | Time-zone offset dropped |
| `MV-TYPE-TZ-ADDED` | info | Target adds a time zone; check the session time zone used by the load |
| `MV-TYPE-FRACTIONAL` | warning | Fractional seconds truncated |
| `MV-TYPE-TIME-DROPPED` | error | Datetime mapped to DATE (warning for Oracle DATE) |
| `MV-TYPE-PADDING` | info | CHAR became VARCHAR, so trailing-space semantics change |
| `MV-TYPE-SEMANTIC` | info | Compatible conversion with different semantics (bit->bool, GUID->uuid ...) |
| `MV-TYPE-LOSSY` | warning | Typed value stored as text or binary |
| `MV-TYPE-MISMATCH` | error | Incompatible type families |
| `MV-COLLATION-CI` | warning | Case-insensitive SQL Server collation migrated to a case-sensitive target |

## Nullability, defaults, identity

| Rule | Default severity | Meaning |
|---|---|---|
| `MV-NULL-RELAXED` | warning | NOT NULL lost on the target |
| `MV-NULL-TIGHTENED` | error | Target is NOT NULL where the source allows NULLs |
| `MV-IDENTITY-LOST` | warning | Identity/auto-number has no generator on the target |
| `MV-IDENTITY-RESEED` | info | Reminder: re-seed the identity/sequence after the load |
| `MV-DEFAULT-MISSING` | warning | Column default missing on the target |
| `MV-DEFAULT-DIFF` | info | Default expression differs after normalisation |

## Keys, indexes, constraints

| Rule | Default severity | Meaning |
|---|---|---|
| `MV-PK-MISSING` | error | Primary key missing (info on data warehouses) |
| `MV-PK-DIFF` | error | Primary key columns differ |
| `MV-PK-EXTRA` | info | Primary key exists only on the target |
| `MV-FK-MISSING` | error | Foreign key missing (info on data warehouses) |
| `MV-FK-RULE` | warning | ON DELETE action differs |
| `MV-UQ-MISSING` | error | Unique index/constraint missing |
| `MV-IDX-MISSING` | warning | Non-unique index missing |
| `MV-CHECK-MISSING` | warning | CHECK constraints missing |
| `MV-WAREHOUSE` | info | Target is a warehouse: indexes skipped, constraints informational |

## Code objects

| Rule | Default severity | Meaning |
|---|---|---|
| `MV-CODE-MISSING` | warning | View/procedure/function/trigger not found on the target |
| `MV-CODE-NOEQUIV` | info | Object type has no direct equivalent on the target (package, synonym) |

## Data

| Rule | Default severity | Meaning |
|---|---|---|
| `MV-ROWCOUNT` | error | Exact row counts differ beyond the tolerance |
| `MV-PROFILE-NULLS` | error | NULL count differs |
| `MV-PROFILE-MIN` | error | Column minimum differs |
| `MV-PROFILE-MAX` | error | Column maximum differs |
| `MV-PROFILE-SUM` | error | Column sum differs (numeric checksum) |
| `MV-PROFILE-MIN_LEN` | error | Shortest string length differs |
| `MV-PROFILE-MAX_LEN` | error | Longest string length differs (truncation) |
| `MV-SAMPLE-MISSING` | error | Sampled source rows not found in target by primary key |
| `MV-SAMPLE-DIFF` | error | Sampled row values differ |
| `MV-SAMPLE-NOPK` | info | Row sampling skipped: no usable primary key |
| `MV-DATA-ERROR` | warning | A data check query failed for this table |

## Reconciliation (control totals)

| Rule | Default severity | Meaning |
|---|---|---|
| `MV-RECON-PASS` | info | Control total reconciles exactly for every group |
| `MV-RECON-MISMATCH` | error | Control total (count or sum) differs for a group |
| `MV-RECON-GROUP-MISSING` | error | A group (currency, branch, GL code ...) exists on one side only |
| `MV-RECON-ERROR` | error | A reconciliation could not run (missing table/column or query error) |

## Sensitive data & compliance

| Rule | Default severity | Meaning |
|---|---|---|
| `MV-PII-INVENTORY` | info | Sensitive columns in scope (card, account, national id, personal data) |
| `MV-PCI-SAD-STORED` | error | CVV / PIN / track data stored: PCI DSS forbids it after authorisation |
| `MV-ENCRYPTION-LOST` | error | Column encrypted at source is clear text on the target |
| `MV-PCI-PAN-CLEAR` | warning | Card number column is plain text on the target; confirm tokenisation |
| `MV-RESIDENCY` | error | Target region is outside the approved regions |
| `MV-RESIDENCY-UNKNOWN` | warning | Target region could not be determined; residency not verified |
| `MV-RESIDENCY-OK` | info | Target region is approved |

## Banking policy

`policy: banking` raises these to **error**:

* MV-NULL-RELAXED
* MV-CHECK-MISSING
* MV-IDENTITY-LOST
* MV-TYPE-TZ
* MV-FK-RULE
* MV-COL-EXTRA-NOTNULL
* MV-DATA-ERROR
* MV-COLLATION-CI
* MV-TYPE-PRECISION / UNBOUNDED / RANGE / LOSSY on monetary columns
* MV-CODE-MISSING for triggers
