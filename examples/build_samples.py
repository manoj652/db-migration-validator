"""Build the sample snapshots used by the demo, the docs and the tests.

    python examples/build_samples.py

Two banking migrations, each with defects that are typical of real programmes planted in the target:

* SQL Server ``CoreBanking`` (on-prem)  ->  Amazon Aurora PostgreSQL (us-east-1; the bank only allows ap-south-1)
* Oracle ``LOANS`` (on-prem)            ->  Google Cloud AlloyDB (asia-south1)
"""

from __future__ import annotations

from pathlib import Path

from migval.models import CheckConstraint, CodeObject, Column, ForeignKey, Index, Snapshot, Table

OUT = Path(__file__).parent / "samples"
CI = "SQL_Latin1_General_CP1_CI_AS"


def C(
    name,
    t,
    ordinal,
    nullable=True,
    length=None,
    precision=None,
    scale=None,
    default=None,
    identity=False,
    computed=False,
    collation=None,
    encrypted=False,
):
    return Column(
        name=name,
        data_type=t,
        ordinal=ordinal,
        nullable=nullable,
        length=length,
        precision=precision,
        scale=scale,
        default=default,
        is_identity=identity,
        is_computed=computed,
        collation=collation,
        encrypted=encrypted,
    )


def PK(name, *cols):
    return Index(name, list(cols), unique=True, primary=True, clustered=True)


# --------------------------------------------------------------------------- SQL Server CoreBanking (source)
def sqlserver_source() -> Snapshot:
    branches = Table(
        "dbo",
        "Branches",
        [
            C("BranchCode", "char", 1, False, 6, collation=CI),
            C("BranchName", "nvarchar", 2, False, 100, collation=CI),
            C("IFSC", "char", 3, False, 11, collation=CI),
            C("City", "nvarchar", 4, True, 60, collation=CI),
        ],
        primary_key=["BranchCode"],
        indexes=[PK("PK_Branches", "BranchCode")],
        row_count_estimate=412,
    )
    customers = Table(
        "dbo",
        "Customers",
        [
            C("CustomerId", "bigint", 1, False, identity=True),
            C("CIF", "varchar", 2, False, 20, collation=CI),
            C("FullName", "nvarchar", 3, False, 200, collation=CI),
            C("DateOfBirth", "date", 4, True),
            C("NationalId", "varchar", 5, True, 20, collation=CI, encrypted=True),
            C("Email", "nvarchar", 6, True, 320, collation=CI),
            C("MobileNumber", "varchar", 7, True, 20, collation=CI),
            C("KycStatus", "char", 8, False, 1, default="('P')", collation=CI),
            C("CreatedAt", "datetime2", 9, False, scale=7, default="(sysutcdatetime())"),
        ],
        primary_key=["CustomerId"],
        indexes=[PK("PK_Customers", "CustomerId"), Index("UX_Customers_CIF", ["CIF"], unique=True)],
        row_count_estimate=1_284_330,
    )
    accounts = Table(
        "dbo",
        "Accounts",
        [
            C("AccountId", "bigint", 1, False, identity=True),
            C("AccountNumber", "varchar", 2, False, 20, collation=CI),
            C("CustomerId", "bigint", 3, False),
            C("BranchCode", "char", 4, False, 6, collation=CI),
            C("ProductCode", "varchar", 5, False, 10, collation=CI),
            C("CurrencyCode", "char", 6, False, 3, collation=CI),
            C("Balance", "decimal", 7, False, precision=19, scale=4, default="((0))"),
            C("AvailableBalance", "decimal", 8, False, precision=19, scale=4, default="((0))"),
            C("OverdraftLimit", "decimal", 9, True, precision=19, scale=4),
            C("Status", "char", 10, False, 1, collation=CI),
            C("OpenedOn", "date", 11, False),
        ],
        primary_key=["AccountId"],
        indexes=[
            PK("PK_Accounts", "AccountId"),
            Index("UX_Accounts_Number", ["AccountNumber"], unique=True),
            Index("IX_Accounts_Customer", ["CustomerId"]),
        ],
        foreign_keys=[
            ForeignKey("FK_Accounts_Customers", ["CustomerId"], "dbo", "Customers", ["CustomerId"]),
            ForeignKey("FK_Accounts_Branches", ["BranchCode"], "dbo", "Branches", ["BranchCode"]),
        ],
        checks=[
            CheckConstraint("CK_Accounts_Status", "([Status]='C' OR [Status]='D' OR [Status]='A')"),
            CheckConstraint("CK_Accounts_Overdraft", "([OverdraftLimit]>=(0))"),
        ],
        row_count_estimate=2_906_114,
    )
    txns = Table(
        "dbo",
        "Transactions",
        [
            C("TxnId", "bigint", 1, False, identity=True),
            C("AccountId", "bigint", 2, False),
            C("TxnRef", "uniqueidentifier", 3, False),
            C("TxnType", "char", 4, False, 2, collation=CI),
            C("Amount", "money", 5, False),
            C("CurrencyCode", "char", 6, False, 3, collation=CI),
            C("BookingTs", "datetimeoffset", 7, False, scale=7),
            C("ValueDate", "date", 8, False),
            C("Narrative", "nvarchar", 9, True, 140, collation=CI),
            C("ChannelCode", "varchar", 10, False, 10, collation=CI),
        ],
        primary_key=["TxnId"],
        indexes=[
            PK("PK_Transactions", "TxnId"),
            Index("UX_Transactions_Ref", ["TxnRef"], unique=True),
            Index("IX_Transactions_Account_Booking", ["AccountId", "BookingTs"]),
        ],
        foreign_keys=[
            ForeignKey("FK_Transactions_Accounts", ["AccountId"], "dbo", "Accounts", ["AccountId"])
        ],
        checks=[CheckConstraint("CK_Transactions_Amount", "([Amount]<>(0))")],
        row_count_estimate=412_877_051,
        partitioned=True,
    )
    cards = Table(
        "dbo",
        "Cards",
        [
            C("CardId", "bigint", 1, False, identity=True),
            C("AccountId", "bigint", 2, False),
            C("CardNumber", "varchar", 3, False, 19, collation=CI, encrypted=True),
            C("ExpiryMonth", "tinyint", 4, False),
            C("ExpiryYear", "smallint", 5, False),
            C("CVV2", "char", 6, True, 3, collation=CI),  # legacy column nobody dropped
            C("CardStatus", "char", 7, False, 1, collation=CI),
        ],
        primary_key=["CardId"],
        indexes=[PK("PK_Cards", "CardId")],
        foreign_keys=[ForeignKey("FK_Cards_Accounts", ["AccountId"], "dbo", "Accounts", ["AccountId"])],
        row_count_estimate=1_902_455,
    )
    gl = Table(
        "dbo",
        "GLEntries",
        [
            C("EntryId", "bigint", 1, False, identity=True),
            C("JournalId", "bigint", 2, False),
            C("GLCode", "varchar", 3, False, 12, collation=CI),
            C("DebitAmount", "decimal", 4, False, precision=19, scale=4, default="((0))"),
            C("CreditAmount", "decimal", 5, False, precision=19, scale=4, default="((0))"),
            C("CurrencyCode", "char", 6, False, 3, collation=CI),
            C("PostingDate", "date", 7, False),
        ],
        primary_key=["EntryId"],
        indexes=[PK("PK_GLEntries", "EntryId"), Index("IX_GL_Journal", ["JournalId"])],
        checks=[CheckConstraint("CK_GL_OneSided", "([DebitAmount]=(0) OR [CreditAmount]=(0))")],
        row_count_estimate=96_400_220,
    )
    audit = Table(
        "dbo",
        "AuditTrail",
        [
            C("AuditId", "bigint", 1, False, identity=True),
            C("TableName", "nvarchar", 2, False, 128, collation=CI),
            C("RecordId", "bigint", 3, False),
            C("Action", "char", 4, False, 1, collation=CI),
            C("ChangedBy", "nvarchar", 5, False, 128, collation=CI),
            C("ChangedAt", "datetime2", 6, False, scale=3, default="(sysutcdatetime())"),
        ],
        primary_key=["AuditId"],
        indexes=[PK("PK_AuditTrail", "AuditId")],
        row_count_estimate=730_118_004,
    )
    return Snapshot(
        engine="sqlserver",
        database="CoreBanking",
        platform="on-prem",
        service="sqlserver",
        server_version="Microsoft SQL Server 2016 (SP3) 13.0.6300.2 (X64) Enterprise Edition",
        captured_at="2026-11-30T09:12:44+00:00",
        tables=[accounts, audit, branches, cards, customers, gl, txns],
        code_objects=[
            CodeObject("dbo", "vw_AccountBalances", "view", "a1"),
            CodeObject("dbo", "vw_DailyPositions", "view", "a2"),
            CodeObject("dbo", "usp_PostTransaction", "procedure", "b1"),
            CodeObject("dbo", "usp_EndOfDay", "procedure", "b2"),
            CodeObject("dbo", "fn_AvailableBalance", "function", "c1"),
            CodeObject("dbo", "trg_Transactions_Audit", "trigger", "d1", parent="Transactions"),
            CodeObject("dbo", "trg_Accounts_Audit", "trigger", "d2", parent="Accounts"),
            CodeObject("dbo", "seq_JournalId", "sequence"),
            CodeObject("dbo", "Ledger", "synonym"),
        ],
    )


# --------------------------------------------------------------------------- Aurora PostgreSQL (target)
def aurora_target() -> Snapshot:
    branches = Table(
        "core",
        "branches",
        [
            C("branch_code", "character", 1, False, 6),
            C("branch_name", "character varying", 2, False, 100),
            C("ifsc", "character", 3, False, 11),
            C("city", "character varying", 4, True, 60),
        ],
        primary_key=["branch_code"],
        indexes=[PK("branches_pkey", "branch_code")],
        row_count_estimate=412,
    )
    customers = Table(
        "core",
        "customers",
        [
            C("customer_id", "bigint", 1, False, identity=True),
            C("cif", "character varying", 2, False, 20),
            C("full_name", "character varying", 3, False, 200),
            C("date_of_birth", "date", 4, True),
            C("national_id", "character varying", 5, True, 20),  # DEFECT: encryption lost
            C("email", "character varying", 6, True, 320),
            C("mobile_number", "character varying", 7, True, 20),
            C("kyc_status", "character", 8, False, 1, default="'P'::bpchar"),
            C(
                "created_at",
                "timestamp without time zone",
                9,
                False,
                scale=6,
                default="(now() AT TIME ZONE 'utc')",
            ),
        ],
        primary_key=["customer_id"],
        indexes=[PK("customers_pkey", "customer_id"), Index("ux_customers_cif", ["cif"], unique=True)],
        row_count_estimate=1_284_330,
    )
    accounts = Table(
        "core",
        "accounts",
        [
            C("account_id", "bigint", 1, False, identity=True),
            C("account_number", "character varying", 2, False, 20),
            C("customer_id", "bigint", 3, False),
            C("branch_code", "character", 4, False, 6),
            C("product_code", "character varying", 5, False, 10),
            C("currency_code", "character", 6, False, 3),
            C("balance", "numeric", 7, False, precision=18, scale=2, default="0"),  # DEFECT: scale 4 -> 2
            C("available_balance", "numeric", 8, False, precision=19, scale=4, default="0"),
            C("overdraft_limit", "numeric", 9, True, precision=19, scale=4),
            C("status", "character", 10, True, 1),  # DEFECT: NOT NULL lost
            C("opened_on", "date", 11, False),
        ],
        primary_key=["account_id"],
        indexes=[
            PK("accounts_pkey", "account_id"),
            Index("ux_accounts_number", ["account_number"], unique=True),
            Index("ix_accounts_customer", ["customer_id"]),
        ],
        foreign_keys=[
            ForeignKey("fk_accounts_customers", ["customer_id"], "core", "customers", ["customer_id"]),
            ForeignKey("fk_accounts_branches", ["branch_code"], "core", "branches", ["branch_code"]),
        ],
        checks=[CheckConstraint("ck_accounts_overdraft", "CHECK ((overdraft_limit >= (0)::numeric))")],
        row_count_estimate=2_906_114,
    )  # DEFECT: status check lost
    txns = Table(
        "core",
        "transactions",
        [
            C("txn_id", "bigint", 1, False),  # DEFECT: identity lost
            C("account_id", "bigint", 2, False),
            C("txn_ref", "uuid", 3, False),
            C("txn_type", "character", 4, False, 2),
            C("amount", "double precision", 5, False),  # DEFECT: money -> float
            C("currency_code", "character", 6, False, 3),
            C("booking_ts", "timestamp without time zone", 7, False, scale=6),  # DEFECT: offset dropped
            C("value_date", "date", 8, False),
            C("narrative", "character varying", 9, True, 140),
            C("channel_code", "character varying", 10, False, 10),
        ],
        primary_key=["txn_id"],
        indexes=[PK("transactions_pkey", "txn_id"), Index("ux_transactions_ref", ["txn_ref"], unique=True)],
        checks=[CheckConstraint("ck_transactions_amount", "CHECK ((amount <> (0)::double precision))")],
        row_count_estimate=412_876_990,
    )  # DEFECT: FK + index missing
    cards = Table(
        "core",
        "cards",
        [
            C("card_id", "bigint", 1, False, identity=True),
            C("account_id", "bigint", 2, False),
            C("card_number", "character varying", 3, False, 19),  # DEFECT: PAN in clear
            C("expiry_month", "smallint", 4, False),
            C("expiry_year", "smallint", 5, False),
            C("cvv2", "character", 6, True, 3),  # DEFECT: CVV migrated
            C("card_status", "character", 7, False, 1),
        ],
        primary_key=["card_id"],
        indexes=[PK("cards_pkey", "card_id")],
        foreign_keys=[ForeignKey("fk_cards_accounts", ["account_id"], "core", "accounts", ["account_id"])],
        row_count_estimate=1_902_455,
    )
    gl = Table(
        "core",
        "gl_entries",
        [
            C("entry_id", "bigint", 1, False, identity=True),
            C("journal_id", "bigint", 2, False),
            C("gl_code", "character varying", 3, False, 12),
            C("debit_amount", "numeric", 4, False, precision=19, scale=4, default="0"),
            C("credit_amount", "numeric", 5, False, precision=19, scale=4, default="0"),
            C("currency_code", "character", 6, False, 3),
            C("posting_date", "date", 7, False),
        ],
        primary_key=["entry_id"],
        indexes=[PK("gl_entries_pkey", "entry_id"), Index("ix_gl_journal", ["journal_id"])],
        checks=[CheckConstraint("ck_gl_one_sided", "CHECK (((debit_amount = 0) OR (credit_amount = 0)))")],
        row_count_estimate=96_400_220,
    )
    flyway = Table(
        "core",
        "flyway_schema_history",
        [
            C("installed_rank", "integer", 1, False),
            C("version", "character varying", 2, True, 50),
        ],
        primary_key=["installed_rank"],
        row_count_estimate=57,
    )
    return Snapshot(  # DEFECT: audit_trail missing
        engine="postgres",
        database="corebanking",
        platform="aws",
        service="aurora-postgresql",
        server_version="PostgreSQL 16.4 on aarch64-unknown-linux-gnu",
        captured_at="2026-11-30T09:13:02+00:00",
        region="us-east-1",  # DEFECT: outside India
        tables=[accounts, branches, cards, customers, flyway, gl, txns],
        code_objects=[
            CodeObject("core", "vw_account_balances", "view", "x1"),
            CodeObject("core", "usp_post_transaction", "procedure", "x2"),
            CodeObject("core", "fn_available_balance", "function", "x3"),
            CodeObject("core", "trg_accounts_audit", "trigger", "x4", parent="accounts"),
            CodeObject("core", "seq_journal_id", "sequence"),
        ],
    )


# --------------------------------------------------------------------------- Oracle LOANS (source)
def oracle_source() -> Snapshot:
    loans = Table(
        "LOANS",
        "LOAN_ACCOUNTS",
        [
            C("LOAN_ID", "NUMBER", 1, False, precision=12, scale=0),
            C("CUSTOMER_ID", "NUMBER", 2, False, precision=12, scale=0),
            C("PRODUCT_CODE", "VARCHAR2", 3, False, 10),
            C("BRANCH_CODE", "VARCHAR2", 4, False, 6),
            C("PRINCIPAL_AMT", "NUMBER", 5, False, precision=18, scale=2),
            C("INTEREST_RATE", "NUMBER", 6, False, precision=7, scale=4),
            C("DISBURSED_ON", "DATE", 7, False),
            C("MATURITY_DATE", "DATE", 8, False),
            C("STATUS", "VARCHAR2", 9, False, 10, default="'ACTIVE'"),
            C("PAN_NUMBER", "VARCHAR2", 10, True, 10),
            C("REVIEW_SEQ", "NUMBER", 11, True),
        ],
        primary_key=["LOAN_ID"],
        indexes=[
            PK("LOAN_ACCOUNTS_PK", "LOAN_ID"),
            Index("LOAN_CUST_IX", ["CUSTOMER_ID"]),
            Index("LOAN_PRODUCT_IX", ["PRODUCT_CODE", "STATUS"]),
        ],
        checks=[CheckConstraint("LOAN_RATE_CK", "interest_rate between 0 and 100")],
        row_count_estimate=3_402_118,
    )
    sched = Table(
        "LOANS",
        "REPAYMENT_SCHEDULE",
        [
            C("LOAN_ID", "NUMBER", 1, False, precision=12, scale=0),
            C("INSTALLMENT_NO", "NUMBER", 2, False, precision=4, scale=0),
            C("DUE_DATE", "DATE", 3, False),
            C("EMI_AMT", "NUMBER", 4, False, precision=18, scale=2),
            C("PRINCIPAL_COMPONENT", "NUMBER", 5, False, precision=18, scale=2),
            C("INTEREST_COMPONENT", "NUMBER", 6, False, precision=18, scale=2),
            C("PAID_FLAG", "CHAR", 7, False, 1, default="'N'"),
        ],
        primary_key=["LOAN_ID", "INSTALLMENT_NO"],
        indexes=[PK("REPAY_SCHED_PK", "LOAN_ID", "INSTALLMENT_NO")],
        foreign_keys=[ForeignKey("REPAY_LOAN_FK", ["LOAN_ID"], "LOANS", "LOAN_ACCOUNTS", ["LOAN_ID"])],
        row_count_estimate=118_200_441,
    )
    accr = Table(
        "LOANS",
        "INTEREST_ACCRUALS",
        [
            C("ACCRUAL_ID", "NUMBER", 1, False, precision=15, scale=0),
            C("LOAN_ID", "NUMBER", 2, False, precision=12, scale=0),
            C("ACCRUAL_DATE", "DATE", 3, False),
            C("ACCRUED_AMT", "NUMBER", 4, False),
            C("DAY_COUNT_BASIS", "VARCHAR2", 5, False, 10),
        ],
        primary_key=["ACCRUAL_ID"],
        indexes=[PK("ACCRUALS_PK", "ACCRUAL_ID")],
        foreign_keys=[ForeignKey("ACCR_LOAN_FK", ["LOAN_ID"], "LOANS", "LOAN_ACCOUNTS", ["LOAN_ID"])],
        row_count_estimate=902_557_310,
        partitioned=True,
    )
    coll = Table(
        "LOANS",
        "COLLATERAL",
        [
            C("COLLATERAL_ID", "NUMBER", 1, False, precision=12, scale=0),
            C("LOAN_ID", "NUMBER", 2, False, precision=12, scale=0),
            C("COLLATERAL_TYPE", "VARCHAR2", 3, False, 20),
            C("VALUATION_AMT", "NUMBER", 4, False, precision=18, scale=2),
            C("VALUED_ON", "DATE", 5, False),
        ],
        primary_key=["COLLATERAL_ID"],
        indexes=[PK("COLLATERAL_PK", "COLLATERAL_ID")],
        foreign_keys=[ForeignKey("COLL_LOAN_FK", ["LOAN_ID"], "LOANS", "LOAN_ACCOUNTS", ["LOAN_ID"])],
        row_count_estimate=1_090_004,
    )
    return Snapshot(
        engine="oracle",
        database="LOANPDB",
        platform="on-prem",
        service="oracle",
        server_version="Oracle 19.21.0.0.0",
        captured_at="2026-11-30T10:02:10+00:00",
        tables=[coll, accr, loans, sched],
        code_objects=[
            CodeObject("LOANS", "V_LOAN_BOOK", "view"),
            CodeObject("LOANS", "LOAN_PKG", "package"),
            CodeObject("LOANS", "PROC_ACCRUE_INTEREST", "procedure"),
            CodeObject("LOANS", "PROC_RECALC_SCHEDULE", "procedure"),
            CodeObject("LOANS", "TRG_LOAN_STATUS_HIST", "trigger", parent="LOAN_ACCOUNTS"),
            CodeObject("LOANS", "LOAN_ID_SEQ", "sequence"),
        ],
    )


# --------------------------------------------------------------------------- AlloyDB (target)
def alloydb_target() -> Snapshot:
    loans = Table(
        "loans",
        "loan_accounts",
        [
            C("loan_id", "bigint", 1, False),
            C("customer_id", "bigint", 2, False),
            C("product_code", "character varying", 3, False, 10),
            C("branch_code", "character varying", 4, False, 6),
            C("principal_amt", "numeric", 5, False, precision=18, scale=2),
            C("interest_rate", "numeric", 6, False, precision=7, scale=4),
            C("disbursed_on", "date", 7, False),  # Oracle DATE -> date
            C("maturity_date", "date", 8, False),
            C("status", "character varying", 9, False, 10, default="'ACTIVE'::character varying"),
            C("pan_number", "character varying", 10, True, 10),
            C("review_seq", "bigint", 11, True),  # unconstrained NUMBER
        ],
        primary_key=["loan_id"],
        indexes=[
            PK("loan_accounts_pk", "loan_id"),
            Index("loan_cust_ix", ["customer_id"]),
        ],  # product ix missing
        checks=[
            CheckConstraint(
                "loan_rate_ck",
                "CHECK (((interest_rate >= (0)::numeric) AND (interest_rate <= (100)::numeric)))",
            )
        ],
        row_count_estimate=3_402_118,
    )
    sched = Table(
        "loans",
        "repayment_schedule",
        [
            C("loan_id", "bigint", 1, False),
            C("installment_no", "smallint", 2, False),
            C("due_date", "timestamp without time zone", 3, False, scale=0),
            C("emi_amt", "numeric", 4, False, precision=18, scale=2),
            C("principal_component", "numeric", 5, False, precision=18, scale=2),
            C("interest_component", "numeric", 6, False, precision=18, scale=2),
            C("paid_flag", "character", 7, False, 1, default="'N'::bpchar"),
        ],
        primary_key=["loan_id", "installment_no"],
        indexes=[PK("repay_sched_pk", "loan_id", "installment_no")],
        foreign_keys=[ForeignKey("repay_loan_fk", ["loan_id"], "loans", "loan_accounts", ["loan_id"])],
        row_count_estimate=118_200_441,
    )
    accr = Table(
        "loans",
        "interest_accruals",
        [
            C("accrual_id", "bigint", 1, False),
            C("loan_id", "bigint", 2, False),
            C("accrual_date", "timestamp without time zone", 3, False, scale=0),
            C("accrued_amt", "numeric", 4, False),
            C("day_count_basis", "character varying", 5, False, 10),
        ],
        primary_key=["accrual_id"],
        indexes=[PK("accruals_pk", "accrual_id")],
        foreign_keys=[ForeignKey("accr_loan_fk", ["loan_id"], "loans", "loan_accounts", ["loan_id"])],
        row_count_estimate=902_557_310,
        partitioned=True,
    )
    coll = Table(
        "loans",
        "collateral",
        [
            C("collateral_id", "bigint", 1, False),
            C("loan_id", "bigint", 2, False),
            C("collateral_type", "character varying", 3, False, 20),
            C("valuation_amt", "numeric", 4, False, precision=18, scale=2),
            C("valued_on", "timestamp without time zone", 5, False, scale=0),
        ],
        primary_key=["collateral_id"],
        indexes=[PK("collateral_pk", "collateral_id")],
        foreign_keys=[ForeignKey("coll_loan_fk", ["loan_id"], "loans", "loan_accounts", ["loan_id"])],
        row_count_estimate=1_090_004,
    )
    return Snapshot(
        engine="postgres",
        database="loans",
        platform="gcp",
        service="alloydb",
        server_version="PostgreSQL 16.3 (AlloyDB)",
        captured_at="2026-11-30T10:02:31+00:00",
        region="asia-south1",
        tables=[coll, accr, loans, sched],
        code_objects=[
            CodeObject("loans", "v_loan_book", "view"),
            CodeObject("loans", "proc_accrue_interest", "procedure"),
            CodeObject("loans", "trg_loan_status_hist", "trigger", parent="loan_accounts"),
            CodeObject("loans", "loan_id_seq", "sequence"),
        ],
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    sqlserver_source().save(OUT / "sqlserver_corebanking.json")
    aurora_target().save(OUT / "aurora_postgres_corebanking.json")
    oracle_source().save(OUT / "oracle_loans.json")
    alloydb_target().save(OUT / "alloydb_loans.json")
    print(f"Wrote samples to {OUT}")


if __name__ == "__main__":
    main()
