"""Curated root-cause notes per rule, returned by the `explain_rule` tool.

The model explains findings from this text and the finding itself, so explanations stay
grounded in what migval actually checked.
"""

from __future__ import annotations

# rule: (typical root cause, fix strategy)
KNOWLEDGE: dict[str, tuple[str, str]] = {
    "MV-RESIDENCY": (
        "The target was provisioned in a region outside the approved list, often a default region "
        "in an infrastructure template or console.",
        "Re-provision the target in an approved region and re-run the load; no data may stay in the "
        "unapproved region. Record the regulator-approved region list in the config.",
    ),
    "MV-RESIDENCY-UNKNOWN": (
        "Azure and GCP endpoint host names do not reveal the region, so migval could not verify it.",
        "Set `target.region` in the config so residency is verified on every run.",
    ),
    "MV-PCI-SAD-STORED": (
        "A card security code (CVV/CVC) or PIN column was migrated as-is. PCI DSS Req. 3.3.1 forbids "
        "storing sensitive authentication data after authorisation, whatever the encryption.",
        "Drop the column on the target (destructive, needs data-owner sign-off), purge it from staging "
        "and backups, and remove it from the source.",
    ),
    "MV-ENCRYPTION-LOST": (
        "The source column was encrypted (SQL Server Always Encrypted / Oracle TDE column) but the "
        "migration tool decrypted it and loaded clear text.",
        "Re-encrypt or tokenise on the target (KMS-backed column encryption, pgcrypto, or vault "
        "tokenisation) and reload; restrict who can read the column meanwhile.",
    ),
    "MV-PCI-PAN-CLEAR": (
        "Card numbers are stored as plain text on the target.",
        "Confirm the values are tokens or truncated; otherwise encrypt or tokenise them (PCI DSS 3.5).",
    ),
    "MV-TYPE-SCALE": (
        "The schema conversion tool mapped a money column to a type with fewer decimal places "
        "(e.g. decimal(19,4) -> numeric(18,2)), so every value is rounded on load.",
        "Widen the target column to the source precision and scale, then reload the column: "
        "rounded digits do not come back by themselves.",
    ),
    "MV-TYPE-PRECISION": (
        "An exact money type became a binary floating-point type, which cannot hold most decimal "
        "fractions exactly; sums drift.",
        "Change the target to an exact numeric type with the source precision and scale, and reload.",
    ),
    "MV-TYPE-NARROW": (
        "The target numeric type is smaller than the source, so large values overflow or fail to load.",
        "Widen the target column to a type that holds the source range.",
    ),
    "MV-TYPE-LENGTH": (
        "A string or binary column is shorter on the target, so longer values are truncated or rejected.",
        "Widen the target column to the source length and reload truncated rows.",
    ),
    "MV-TYPE-TZ": (
        "A time-zone-aware timestamp became a local timestamp, so the offset is lost and booking times "
        "shift by the session time zone.",
        "Use a time-zone-aware type (timestamptz) and convert with an explicit zone.",
    ),
    "MV-TYPE-TIME-DROPPED": (
        "Oracle DATE carries a time of day; it was mapped to a date-only type and the time is dropped.",
        "Map it to timestamp(0) and reload the column.",
    ),
    "MV-TYPE-FRACTIONAL": (
        "The target timestamp keeps fewer fractional-second digits than the source.",
        "Usually acceptable (PostgreSQL stops at microseconds): record it as an accepted risk.",
    ),
    "MV-TYPE-UNBOUNDED": (
        "An unconstrained Oracle NUMBER was mapped to a bounded type without looking at the data.",
        "Profile the column (min, max, scale) and pick the type from the data.",
    ),
    "MV-NULL-RELAXED": (
        "NOT NULL was not carried over, so the target accepts records the source rejects.",
        "Confirm there are no NULLs, then restore NOT NULL.",
    ),
    "MV-NULL-TIGHTENED": (
        "The target is NOT NULL where the source allows NULLs, so some rows will fail to load.",
        "Relax the target or clean the source NULLs: a business decision.",
    ),
    "MV-FK-MISSING": (
        "Foreign keys are often dropped to speed up the bulk load and never recreated.",
        "Check for orphans, then recreate the FK (NOT VALID + VALIDATE on PostgreSQL).",
    ),
    "MV-UQ-MISSING": (
        "A unique index or constraint was not recreated, so duplicates can load.",
        "Check for duplicates, then recreate the unique index.",
    ),
    "MV-PK-MISSING": (
        "The primary key was not recreated, so duplicate rows load silently.",
        "Check for duplicates and NULLs, then add the primary key.",
    ),
    "MV-CHECK-MISSING": (
        "CHECK constraints that encode business rules (allowed statuses, overdraft limits) were not "
        "ported by the conversion tool.",
        "Translate each expression to the target dialect, check existing rows, then add it.",
    ),
    "MV-IDENTITY-LOST": (
        "The column was loaded with explicit ids but no generator was created on the target, so new "
        "inserts need application-supplied ids or fail.",
        "Add an identity (GENERATED BY DEFAULT) and re-seed it past MAX(id).",
    ),
    "MV-IDENTITY-RESEED": (
        "After a bulk load with explicit ids, the generator still starts at 1.",
        "Re-seed the sequence past MAX(id) before go-live.",
    ),
    "MV-TBL-MISSING": (
        "The table was excluded from the migration task or failed to create.",
        "Create it on the target, load it, and re-validate.",
    ),
    "MV-COL-MISSING": (
        "The column was dropped or renamed by the conversion, or the mapping is missing.",
        "Add the column (or map the rename in `mapping.columns`) and backfill it.",
    ),
    "MV-COLLATION-CI": (
        "SQL Server compares text case-insensitively by default; PostgreSQL does not, so lookups, joins "
        "and uniqueness behave differently.",
        "Decide per column: citext or a nondeterministic ICU collation, or normalise case in the app.",
    ),
    "MV-CODE-MISSING": (
        "Procedures, views and triggers are not moved by data migration tools and need conversion.",
        "Convert with AWS SCT / SSMA / ora2pg, review, deploy; or record the object as retired.",
    ),
    "MV-IDX-MISSING": (
        "A secondary index was not recreated; queries that rely on it slow down.",
        "Recreate it (CONCURRENTLY on a live PostgreSQL table).",
    ),
    "MV-ROWCOUNT": (
        "Rows were lost or duplicated during the load, or the target was loaded from a later cut.",
        "Re-run the load for the table and reconcile again.",
    ),
    "MV-RECON-MISMATCH": (
        "Control totals (count or sum per currency, branch or GL code) differ between source and target.",
        "Investigate the load for the affected groups; never sign off with a control-total break.",
    ),
}
