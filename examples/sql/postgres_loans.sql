-- Demo TARGET for the Oracle loan book (stands in for AlloyDB / Cloud SQL / Aurora PostgreSQL).
DROP SCHEMA IF EXISTS loans CASCADE;
CREATE SCHEMA loans;
CREATE TABLE loans.loan_accounts (
  loan_id       bigint PRIMARY KEY,
  customer_id   bigint NOT NULL,
  product_code  varchar(10) NOT NULL,
  branch_code   varchar(6) NOT NULL,
  principal_amt numeric(18,2) NOT NULL,
  interest_rate numeric(7,4) NOT NULL CONSTRAINT loan_rate_ck CHECK (interest_rate BETWEEN 0 AND 100),
  disbursed_on  date NOT NULL,                     -- DEFECT: Oracle DATE time of day (12:00) dropped
  status        varchar(10) NOT NULL DEFAULT 'ACTIVE',
  pan_number    varchar(10),
  review_seq    bigint                             -- unconstrained NUMBER -> bigint (profile it)
);                                                 -- DEFECT: loan_product_ix missing
CREATE TABLE loans.repayment_schedule (
  loan_id        bigint NOT NULL CONSTRAINT repay_loan_fk REFERENCES loans.loan_accounts (loan_id),
  installment_no smallint NOT NULL,
  due_date       timestamp(0) NOT NULL,
  emi_amt        numeric(18,2) NOT NULL,
  CONSTRAINT repay_sched_pk PRIMARY KEY (loan_id, installment_no)
);
CREATE SEQUENCE loans.loan_id_seq;
CREATE VIEW loans.v_loan_book AS
  SELECT product_code, sum(principal_amt) AS principal FROM loans.loan_accounts GROUP BY product_code;
-- DEFECT: proc_recalc_schedule not converted

INSERT INTO loans.loan_accounts
SELECT 1000 + g, 500 + g % 150, CASE g % 3 WHEN 0 THEN 'HOME' WHEN 1 THEN 'AUTO' ELSE 'PERSONAL' END,
       'BR000' || (1 + g % 3), g * 25000.50, 8.5 + (g % 5) / 4.0, date '2024-01-01' + g, 'ACTIVE',
       'ABCDE' || lpad(g::text, 4, '0') || 'F', g
FROM generate_series(1, 400) g;
INSERT INTO loans.repayment_schedule
SELECT l.loan_id, n, (date '2024-02-05' + n * interval '1 month')::timestamp(0), round(l.principal_amt / 12, 2)
FROM loans.loan_accounts l CROSS JOIN generate_series(1, 12) n;
