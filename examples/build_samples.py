"""Build the sample snapshots used by the demo, the docs and the tests.

    python examples/build_samples.py

Two realistic migrations, each with deliberate, typical defects planted in the target:

* SQL Server ``SalesDB`` (on-prem)  ->  Amazon Aurora PostgreSQL
* Oracle ``HR`` (on-prem)           ->  Google Cloud AlloyDB for PostgreSQL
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
    )


# --------------------------------------------------------------------------- SQL Server -> Aurora PostgreSQL
def sqlserver_source() -> Snapshot:
    customers = Table(
        "dbo",
        "Customers",
        [
            C("CustomerID", "int", 1, False, identity=True),
            C("FirstName", "nvarchar", 2, False, 100, collation=CI),
            C("LastName", "nvarchar", 3, False, 100, collation=CI),
            C("Email", "nvarchar", 4, False, 320, collation=CI),
            C("Phone", "varchar", 5, True, 30, collation=CI),
            C("IsActive", "bit", 6, False, default="((1))"),
            C("CreatedAt", "datetime2", 7, False, scale=7, default="(sysdatetime())"),
            C("RowGuid", "uniqueidentifier", 8, False, default="(newid())"),
        ],
        primary_key=["CustomerID"],
        primary_key_name="PK_Customers",
        indexes=[
            Index("PK_Customers", ["CustomerID"], True, True, True),
            Index("UX_Customers_Email", ["Email"], unique=True),
            Index("IX_Customers_LastName", ["LastName", "FirstName"]),
        ],
        row_count_estimate=184_220,
    )
    orders = Table(
        "dbo",
        "Orders",
        [
            C("OrderID", "bigint", 1, False, identity=True),
            C("CustomerID", "int", 2, False),
            C("OrderDate", "datetime", 3, False, default="(getdate())"),
            C("Status", "nvarchar", 4, False, 20, default="(N'NEW')", collation=CI),
            C("OrderTotal", "money", 5, False, default="((0))"),
            C("ShipperID", "int", 6, True),
            C("ShippedAt", "datetimeoffset", 7, True, scale=7),
            C("TotalWithTax", "money", 8, True, computed=True),
        ],
        primary_key=["OrderID"],
        primary_key_name="PK_Orders",
        indexes=[
            Index("PK_Orders", ["OrderID"], True, True, True),
            Index("IX_Orders_Customer", ["CustomerID", "OrderDate"]),
            Index("IX_Orders_Status", ["Status"]),
        ],
        foreign_keys=[
            ForeignKey(
                "FK_Orders_Customers",
                ["CustomerID"],
                "dbo",
                "Customers",
                ["CustomerID"],
                "NO ACTION",
                "NO ACTION",
            ),
            ForeignKey(
                "FK_Orders_Shippers", ["ShipperID"], "dbo", "Shippers", ["ShipperID"], "SET NULL", "NO ACTION"
            ),
        ],
        checks=[CheckConstraint("CK_Orders_Total", "([OrderTotal]>=(0))")],
        row_count_estimate=2_410_377,
    )
    lines = Table(
        "dbo",
        "OrderLines",
        [
            C("OrderID", "bigint", 1, False),
            C("LineNo", "smallint", 2, False),
            C("ProductID", "int", 3, False),
            C("Quantity", "smallint", 4, False),
            C("UnitPrice", "decimal", 5, False, precision=10, scale=2),
            C("Discount", "real", 6, False, default="((0))"),
            C("LineGuid", "uniqueidentifier", 7, False),
        ],
        primary_key=["OrderID", "LineNo"],
        primary_key_name="PK_OrderLines",
        indexes=[
            Index("PK_OrderLines", ["OrderID", "LineNo"], True, True, True),
            Index("IX_OrderLines_Product", ["ProductID"]),
        ],
        foreign_keys=[
            ForeignKey("FK_OrderLines_Orders", ["OrderID"], "dbo", "Orders", ["OrderID"], "CASCADE"),
            ForeignKey("FK_OrderLines_Products", ["ProductID"], "dbo", "Products", ["ProductID"]),
        ],
        checks=[CheckConstraint("CK_OrderLines_Qty", "([Quantity]>(0))")],
        row_count_estimate=9_877_102,
    )
    products = Table(
        "dbo",
        "Products",
        [
            C("ProductID", "int", 1, False, identity=True),
            C("Sku", "varchar", 2, False, 40, collation=CI),
            C("Name", "nvarchar", 3, False, 200, collation=CI),
            C("Description", "nvarchar", 4, True, -1, collation=CI),
            C("ListPrice", "decimal", 5, False, precision=19, scale=4),
            C("WeightKg", "decimal", 6, True, precision=8, scale=3),
            C("Discontinued", "bit", 7, False, default="((0))"),
        ],
        primary_key=["ProductID"],
        primary_key_name="PK_Products",
        indexes=[
            Index("PK_Products", ["ProductID"], True, True, True),
            Index("UX_Products_Sku", ["Sku"], unique=True),
        ],
        row_count_estimate=12_450,
    )
    shippers = Table(
        "dbo",
        "Shippers",
        [
            C("ShipperID", "int", 1, False, identity=True),
            C("CompanyName", "nvarchar", 2, False, 80, collation=CI),
            C("Phone", "nvarchar", 3, True, 24, collation=CI),
        ],
        primary_key=["ShipperID"],
        primary_key_name="PK_Shippers",
        indexes=[Index("PK_Shippers", ["ShipperID"], True, True, True)],
        row_count_estimate=12,
    )
    employees = Table(
        "dbo",
        "Employees",
        [
            C("EmployeeID", "int", 1, False, identity=True),
            C("ManagerID", "int", 2, True),
            C("FullName", "nvarchar", 3, False, 150, collation=CI),
            C("HireDate", "date", 4, False),
            C("Salary", "decimal", 5, False, precision=12, scale=2),
            C("Notes", "ntext", 6, True, collation=CI),
            C("Photo", "varbinary", 7, True, -1),
            C("BadgeCode", "char", 8, True, 10, collation=CI),
        ],
        primary_key=["EmployeeID"],
        primary_key_name="PK_Employees",
        indexes=[Index("PK_Employees", ["EmployeeID"], True, True, True)],
        foreign_keys=[ForeignKey("FK_Employees_Manager", ["ManagerID"], "dbo", "Employees", ["EmployeeID"])],
        checks=[CheckConstraint("CK_Employees_Salary", "([Salary]>(0))")],
        row_count_estimate=1_204,
    )
    audit = Table(
        "dbo",
        "AuditLog",
        [
            C("AuditID", "bigint", 1, False, identity=True),
            C("TableName", "sysname", 2, False),
            C("Payload", "xml", 3, True),
            C("ChangedAt", "datetime2", 4, False, scale=3, default="(sysutcdatetime())"),
        ],
        primary_key=["AuditID"],
        primary_key_name="PK_AuditLog",
        indexes=[Index("PK_AuditLog", ["AuditID"], True, True, True)],
        row_count_estimate=31_904_551,
    )
    return Snapshot(
        engine="sqlserver",
        database="SalesDB",
        platform="on-prem",
        service="sqlserver",
        server_version="Microsoft SQL Server 2016 (SP3) 13.0.6300.2 (X64)",
        captured_at="2026-11-30T09:12:44+00:00",
        tables=[audit, customers, employees, orders, lines, products, shippers],
        code_objects=[
            CodeObject("dbo", "vw_CustomerOrders", "view", "a1"),
            CodeObject("dbo", "vw_SalesByMonth", "view", "a2"),
            CodeObject("dbo", "usp_PlaceOrder", "procedure", "b1"),
            CodeObject("dbo", "usp_ArchiveOrders", "procedure", "b2"),
            CodeObject("dbo", "fn_OrderTotal", "function", "c1"),
            CodeObject("dbo", "trg_Orders_Audit", "trigger", "d1", parent="Orders"),
            CodeObject("dbo", "seq_InvoiceNo", "sequence"),
            CodeObject("dbo", "Clients", "synonym"),
        ],
    )


def aurora_target() -> Snapshot:
    customers = Table(
        "public",
        "customers",
        [
            C("customer_id", "integer", 1, False, identity=True),
            C("first_name", "character varying", 2, False, 100),
            C("last_name", "character varying", 3, False, 100),
            C("email", "character varying", 4, False, 255),  # 320 -> 255: truncation
            C("phone", "character varying", 5, True, 30),
            C("is_active", "boolean", 6, False, default="true"),
            C("created_at", "timestamp without time zone", 7, False, scale=6, default="now()"),
            C("row_guid", "uuid", 8, False, default="gen_random_uuid()"),
        ],
        primary_key=["customer_id"],
        primary_key_name="customers_pkey",
        indexes=[
            Index("customers_pkey", ["customer_id"], True, True),
            Index("ux_customers_email", ["email"], unique=True),
            Index("ix_customers_last_name", ["last_name", "first_name"]),
        ],
        row_count_estimate=184_220,
    )
    orders = Table(
        "public",
        "orders",
        [
            C("order_id", "bigint", 1, False, identity=True),
            C("customer_id", "integer", 2, False),
            C("order_date", "date", 3, False, default="CURRENT_DATE"),  # datetime -> date
            C(
                "status", "character varying", 4, True, 20, default="'NEW'::character varying"
            ),  # NOT NULL lost
            C("order_total", "numeric", 5, False, precision=12, scale=2, default="0"),  # money scale 4 -> 2
            C("shipper_id", "integer", 6, True),
            C("shipped_at", "timestamp with time zone", 7, True, scale=6),
            C("total_with_tax", "numeric", 8, True, precision=19, scale=4),
        ],
        primary_key=["order_id"],
        primary_key_name="orders_pkey",
        indexes=[
            Index("orders_pkey", ["order_id"], True, True),
            Index("ix_orders_customer", ["customer_id", "order_date"]),
        ],  # IX_Orders_Status missing
        foreign_keys=[
            ForeignKey(
                "fk_orders_customers",
                ["customer_id"],
                "public",
                "customers",
                ["customer_id"],
                "NO ACTION",
                "NO ACTION",
            )
        ],  # FK to shippers missing
        checks=[CheckConstraint("ck_orders_total", "CHECK ((order_total >= (0)::numeric))")],
        row_count_estimate=2_409_950,
    )
    lines = Table(
        "public",
        "order_lines",
        [
            C("order_id", "bigint", 1, False),
            C("line_no", "smallint", 2, False),
            C("product_id", "integer", 3, False),
            C("quantity", "integer", 4, False),
            C("unit_price", "numeric", 5, False, precision=10, scale=2),
            C("discount", "real", 6, False, default="0"),
            C("line_guid", "uuid", 7, False),
            C("loaded_by", "character varying", 8, False, 64),  # NOT NULL, no default
        ],
        primary_key=["order_id", "line_no"],
        primary_key_name="order_lines_pkey",
        indexes=[
            Index("order_lines_pkey", ["order_id", "line_no"], True, True),
            Index("ix_order_lines_product", ["product_id"]),
        ],
        foreign_keys=[
            ForeignKey("fk_order_lines_orders", ["order_id"], "public", "orders", ["order_id"], "CASCADE"),
            ForeignKey("fk_order_lines_products", ["product_id"], "public", "products", ["product_id"]),
        ],
        checks=[CheckConstraint("ck_order_lines_qty", "CHECK ((quantity > 0))")],
        row_count_estimate=9_877_102,
    )
    products = Table(
        "public",
        "products",
        [
            C("product_id", "integer", 1, False, identity=True),
            C("sku", "character varying", 2, False, 40),
            C("name", "character varying", 3, False, 200),
            C("description", "text", 4, True),
            C("list_price", "numeric", 5, False, precision=19, scale=4),
            C("weight_kg", "double precision", 6, True),  # exact -> approximate
            C("discontinued", "boolean", 7, False, default="false"),
        ],
        primary_key=["product_id"],
        primary_key_name="products_pkey",
        indexes=[Index("products_pkey", ["product_id"], True, True)],  # UX_Products_Sku missing
        row_count_estimate=12_450,
    )
    shippers = Table(
        "public",
        "shippers",
        [
            C("shipper_id", "integer", 1, False),  # identity lost
            C("company_name", "character varying", 2, False, 80),
            C("phone", "character varying", 3, True, 24),
        ],
        primary_key=["shipper_id"],
        primary_key_name="shippers_pkey",
        indexes=[Index("shippers_pkey", ["shipper_id"], True, True)],
        row_count_estimate=12,
    )
    employees = Table(
        "public",
        "employees",
        [
            C("employee_id", "integer", 1, False, identity=True),
            C("manager_id", "integer", 2, True),
            C("full_name", "character varying", 3, False, 150),
            C("hire_date", "date", 4, False),
            C("salary", "numeric", 5, False, precision=12, scale=2),
            C("notes", "text", 6, True),
            C("photo", "bytea", 7, True),
            C("badge_code", "character varying", 8, True, 10),
        ],
        primary_key=["employee_id"],
        primary_key_name="employees_pkey",
        indexes=[Index("employees_pkey", ["employee_id"], True, True)],
        foreign_keys=[
            ForeignKey("fk_employees_manager", ["manager_id"], "public", "employees", ["employee_id"])
        ],
        row_count_estimate=1_204,
    )  # CK_Employees_Salary missing
    flyway = Table(
        "public",
        "flyway_schema_history",
        [
            C("installed_rank", "integer", 1, False),
            C("version", "character varying", 2, True, 50),
        ],
        primary_key=["installed_rank"],
        row_count_estimate=41,
    )
    return Snapshot(
        engine="postgres",
        database="salesdb",
        platform="aws",
        service="aurora-postgresql",
        server_version="PostgreSQL 16.4 on aarch64-unknown-linux-gnu",
        captured_at="2026-11-30T09:13:02+00:00",
        tables=[customers, employees, flyway, lines, orders, products, shippers],
        code_objects=[
            CodeObject("public", "vw_customer_orders", "view", "x1"),
            CodeObject("public", "usp_place_order", "procedure", "x2"),
            CodeObject("public", "fn_order_total", "function", "x3"),
            CodeObject("public", "seq_invoice_no", "sequence"),
        ],
    )


# --------------------------------------------------------------------------- Oracle -> AlloyDB
def oracle_source() -> Snapshot:
    dept = Table(
        "HR",
        "DEPARTMENTS",
        [
            C("DEPARTMENT_ID", "NUMBER", 1, False, precision=4, scale=0),
            C("DEPARTMENT_NAME", "VARCHAR2", 2, False, 30),
            C("MANAGER_ID", "NUMBER", 3, True, precision=6, scale=0),
            C("LOCATION_ID", "NUMBER", 4, True, precision=4, scale=0),
        ],
        primary_key=["DEPARTMENT_ID"],
        primary_key_name="DEPT_ID_PK",
        indexes=[Index("DEPT_ID_PK", ["DEPARTMENT_ID"], True, True)],
        row_count_estimate=27,
    )
    emp = Table(
        "HR",
        "EMPLOYEES",
        [
            C("EMPLOYEE_ID", "NUMBER", 1, False, precision=6, scale=0),
            C("FIRST_NAME", "VARCHAR2", 2, True, 20),
            C("LAST_NAME", "VARCHAR2", 3, False, 25),
            C("EMAIL", "VARCHAR2", 4, False, 25),
            C("PHONE_NUMBER", "VARCHAR2", 5, True, 20),
            C("HIRE_DATE", "DATE", 6, False, default="SYSDATE"),
            C("JOB_ID", "VARCHAR2", 7, False, 10),
            C("SALARY", "NUMBER", 8, True, precision=8, scale=2),
            C("COMMISSION_PCT", "NUMBER", 9, True, precision=2, scale=2),
            C("MANAGER_ID", "NUMBER", 10, True, precision=6, scale=0),
            C("DEPARTMENT_ID", "NUMBER", 11, True, precision=4, scale=0),
            C("BONUS", "NUMBER", 12, True),
            C("BIO", "CLOB", 13, True),
            C("UPDATED_AT", "TIMESTAMP WITH TIME ZONE", 14, True, scale=6),
        ],
        primary_key=["EMPLOYEE_ID"],
        primary_key_name="EMP_EMP_ID_PK",
        indexes=[
            Index("EMP_EMP_ID_PK", ["EMPLOYEE_ID"], True, True),
            Index("EMP_EMAIL_UK", ["EMAIL"], unique=True),
            Index("EMP_DEPARTMENT_IX", ["DEPARTMENT_ID"]),
            Index("EMP_NAME_IX", ["LAST_NAME", "FIRST_NAME"]),
        ],
        foreign_keys=[
            ForeignKey("EMP_DEPT_FK", ["DEPARTMENT_ID"], "HR", "DEPARTMENTS", ["DEPARTMENT_ID"]),
            ForeignKey("EMP_MANAGER_FK", ["MANAGER_ID"], "HR", "EMPLOYEES", ["EMPLOYEE_ID"]),
        ],
        checks=[CheckConstraint("EMP_SALARY_MIN", "salary > 0")],
        row_count_estimate=107,
    )
    hist = Table(
        "HR",
        "JOB_HISTORY",
        [
            C("EMPLOYEE_ID", "NUMBER", 1, False, precision=6, scale=0),
            C("START_DATE", "DATE", 2, False),
            C("END_DATE", "DATE", 3, False),
            C("JOB_ID", "VARCHAR2", 4, False, 10),
            C("DEPARTMENT_ID", "NUMBER", 5, True, precision=4, scale=0),
        ],
        primary_key=["EMPLOYEE_ID", "START_DATE"],
        primary_key_name="JHIST_EMP_ID_ST_DATE_PK",
        indexes=[Index("JHIST_EMP_ID_ST_DATE_PK", ["EMPLOYEE_ID", "START_DATE"], True, True)],
        foreign_keys=[ForeignKey("JHIST_EMP_FK", ["EMPLOYEE_ID"], "HR", "EMPLOYEES", ["EMPLOYEE_ID"])],
        checks=[CheckConstraint("JHIST_DATE_INTERVAL", "end_date > start_date")],
        row_count_estimate=10,
    )
    return Snapshot(
        engine="oracle",
        database="ORCLPDB1",
        platform="on-prem",
        service="oracle",
        server_version="Oracle 19.21.0.0.0",
        captured_at="2026-11-30T10:02:10+00:00",
        tables=[dept, emp, hist],
        code_objects=[
            CodeObject("HR", "EMP_DETAILS_VIEW", "view"),
            CodeObject("HR", "EMP_PKG", "package"),
            CodeObject("HR", "SECURE_DML", "procedure"),
            CodeObject("HR", "ADD_JOB_HISTORY", "procedure"),
            CodeObject("HR", "UPDATE_JOB_HISTORY", "trigger", parent="EMPLOYEES"),
            CodeObject("HR", "EMPLOYEES_SEQ", "sequence"),
            CodeObject("HR", "DEPARTMENTS_SEQ", "sequence"),
        ],
    )


def alloydb_target() -> Snapshot:
    dept = Table(
        "hr",
        "departments",
        [
            C("department_id", "smallint", 1, False),
            C("department_name", "character varying", 2, False, 30),
            C("manager_id", "integer", 3, True),
            C("location_id", "smallint", 4, True),
        ],
        primary_key=["department_id"],
        primary_key_name="dept_id_pk",
        indexes=[Index("dept_id_pk", ["department_id"], True, True)],
        row_count_estimate=27,
    )
    emp = Table(
        "hr",
        "employees",
        [
            C("employee_id", "integer", 1, False),
            C("first_name", "character varying", 2, True, 20),
            C("last_name", "character varying", 3, False, 25),
            C("email", "character varying", 4, False, 25),
            C("phone_number", "character varying", 5, True, 20),
            C("hire_date", "date", 6, False, default="CURRENT_DATE"),  # Oracle DATE -> date
            C("job_id", "character varying", 7, False, 10),
            C("salary", "numeric", 8, True, precision=8, scale=2),
            C("commission_pct", "numeric", 9, True, precision=2, scale=2),
            C("manager_id", "integer", 10, True),
            C("department_id", "smallint", 11, True),
            C("bonus", "bigint", 12, True),  # unconstrained NUMBER -> bigint
            C("bio", "text", 13, True),
            C("updated_at", "timestamp with time zone", 14, True, scale=6),
        ],
        primary_key=["employee_id"],
        primary_key_name="emp_emp_id_pk",
        indexes=[
            Index("emp_emp_id_pk", ["employee_id"], True, True),
            Index("emp_email_uk", ["email"], unique=True),
            Index("emp_department_ix", ["department_id"]),
            Index("emp_name_ix", ["last_name", "first_name"]),
        ],
        foreign_keys=[
            ForeignKey("emp_dept_fk", ["department_id"], "hr", "departments", ["department_id"]),
            ForeignKey("emp_manager_fk", ["manager_id"], "hr", "employees", ["employee_id"]),
        ],
        checks=[CheckConstraint("emp_salary_min", "CHECK ((salary > (0)::numeric))")],
        row_count_estimate=107,
    )
    hist = Table(
        "hr",
        "job_history",
        [
            C("employee_id", "integer", 1, False),
            C("start_date", "timestamp without time zone", 2, False, scale=0),
            C("end_date", "timestamp without time zone", 3, False, scale=0),
            C("job_id", "character varying", 4, False, 10),
            C("department_id", "smallint", 5, True),
        ],
        primary_key=["employee_id", "start_date"],
        primary_key_name="jhist_emp_id_st_date_pk",
        indexes=[Index("jhist_emp_id_st_date_pk", ["employee_id", "start_date"], True, True)],
        foreign_keys=[ForeignKey("jhist_emp_fk", ["employee_id"], "hr", "employees", ["employee_id"])],
        row_count_estimate=10,
    )  # JHIST_DATE_INTERVAL missing
    return Snapshot(
        engine="postgres",
        database="hr",
        platform="gcp",
        service="alloydb",
        server_version="PostgreSQL 16.3 (AlloyDB)",
        captured_at="2026-11-30T10:02:31+00:00",
        tables=[dept, emp, hist],
        code_objects=[
            CodeObject("hr", "emp_details_view", "view"),
            CodeObject("hr", "secure_dml", "function"),
            CodeObject("hr", "add_job_history", "procedure"),
            CodeObject("hr", "employees_seq", "sequence"),
            CodeObject("hr", "departments_seq", "sequence"),
        ],
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    sqlserver_source().save(OUT / "sqlserver_salesdb.json")
    aurora_target().save(OUT / "aurora_postgres_salesdb.json")
    oracle_source().save(OUT / "oracle_hr.json")
    alloydb_target().save(OUT / "alloydb_hr.json")
    print(f"Wrote samples to {OUT}")


if __name__ == "__main__":
    main()
