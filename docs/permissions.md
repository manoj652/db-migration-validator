# Least-privilege accounts

`migval` never writes. It reads system catalogs and runs `SELECT COUNT(*)`, aggregate and keyed `SELECT` queries.
Create a dedicated read-only login on each side.

## SQL Server (on-prem, RDS, Cloud SQL, Azure SQL / MI)

```sql
CREATE LOGIN migval_reader WITH PASSWORD = '<strong password>';
USE SalesDB;
CREATE USER migval_reader FOR LOGIN migval_reader;
ALTER ROLE db_datareader ADD MEMBER migval_reader;
GRANT VIEW DEFINITION TO migval_reader;      -- see defaults, computed columns, module text
-- Azure SQL Database (contained user, Entra ID):
-- CREATE USER [migval-sp] FROM EXTERNAL PROVIDER; ALTER ROLE db_datareader ADD MEMBER [migval-sp];
-- GRANT VIEW DEFINITION TO [migval-sp];
```

Tip: point the source at an Availability Group readable secondary (`ApplicationIntent: ReadOnly` in `options`).

## Oracle (on-prem, RDS for Oracle, Oracle Database@Azure / @Google Cloud)

```sql
CREATE USER migval_ro IDENTIFIED BY "<strong password>";
GRANT CREATE SESSION TO migval_ro;
GRANT SELECT_CATALOG_ROLE TO migval_ro;       -- ALL_* views over every schema
GRANT SELECT ANY TABLE TO migval_ro;          -- or per-table: GRANT SELECT ON app.orders TO migval_ro;
-- RDS for Oracle: use rdsadmin.rdsadmin_util.grant_sys_object for individual dictionary views if needed.
```

## PostgreSQL family (Aurora, RDS, Cloud SQL, AlloyDB, Azure Flexible Server)

```sql
CREATE ROLE migval_reader LOGIN PASSWORD '<strong password>';
GRANT pg_read_all_data TO migval_reader;      -- PostgreSQL 14+
-- older versions:
-- GRANT USAGE ON SCHEMA sales TO migval_reader;
-- GRANT SELECT ON ALL TABLES IN SCHEMA sales TO migval_reader;

-- Aurora / RDS IAM auth:      GRANT rds_iam TO migval_reader;
-- Cloud SQL / AlloyDB IAM:    create an IAM database user for the service account, then grant as above
-- Azure Entra ID:             SELECT * FROM pgaadauth_create_principal('migval-sp', false, false);
```

## MySQL family (Aurora, RDS, Cloud SQL, Azure Flexible Server)

```sql
CREATE USER 'migval_reader'@'%' IDENTIFIED BY '<strong password>';
GRANT SELECT, SHOW VIEW ON salesdb.* TO 'migval_reader'@'%';
-- RDS / Aurora IAM: CREATE USER 'migval_iam' IDENTIFIED WITH AWSAuthenticationPlugin AS 'RDS';
```

## Amazon Redshift

```sql
CREATE USER migval_reader PASSWORD '<strong password>';
GRANT USAGE ON SCHEMA edw TO migval_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA edw TO migval_reader;
```

## BigQuery

Grant the service account `roles/bigquery.dataViewer` on the datasets and `roles/bigquery.jobUser` on the project
that runs the queries. Column profiles and row counts run as BigQuery jobs and are billed as queries; set
`column_profile: false` on very large tables if cost matters.

## Secrets

Keep passwords out of the YAML: use `${ENV_VAR}` placeholders fed from your CI secret store, Azure Key Vault,
AWS Secrets Manager or GCP Secret Manager, or use the password-less `auth` modes. `migval` never prints passwords
and keeps them out of snapshots and reports.
