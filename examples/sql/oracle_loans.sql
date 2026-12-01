-- Demo SOURCE: Oracle loan book (run as SYSTEM in FREEPDB1; statements separated by lines containing only "/").
BEGIN EXECUTE IMMEDIATE 'DROP USER loans CASCADE'; EXCEPTION WHEN OTHERS THEN NULL; END;
/
CREATE USER loans IDENTIFIED BY loans_pw QUOTA UNLIMITED ON users
/
CREATE TABLE loans.loan_accounts (
  loan_id       NUMBER(12) CONSTRAINT loan_accounts_pk PRIMARY KEY,
  customer_id   NUMBER(12) NOT NULL,
  product_code  VARCHAR2(10) NOT NULL,
  branch_code   VARCHAR2(6) NOT NULL,
  principal_amt NUMBER(18,2) NOT NULL,
  interest_rate NUMBER(7,4) NOT NULL CONSTRAINT loan_rate_ck CHECK (interest_rate BETWEEN 0 AND 100),
  disbursed_on  DATE NOT NULL,
  status        VARCHAR2(10) DEFAULT 'ACTIVE' NOT NULL,
  pan_number    VARCHAR2(10),
  review_seq    NUMBER
)
/
CREATE INDEX loans.loan_product_ix ON loans.loan_accounts (product_code, status)
/
CREATE TABLE loans.repayment_schedule (
  loan_id        NUMBER(12) NOT NULL CONSTRAINT repay_loan_fk REFERENCES loans.loan_accounts (loan_id),
  installment_no NUMBER(4) NOT NULL,
  due_date       DATE NOT NULL,
  emi_amt        NUMBER(18,2) NOT NULL,
  CONSTRAINT repay_sched_pk PRIMARY KEY (loan_id, installment_no)
)
/
CREATE SEQUENCE loans.loan_id_seq
/
CREATE OR REPLACE VIEW loans.v_loan_book AS
  SELECT product_code, SUM(principal_amt) AS principal FROM loans.loan_accounts GROUP BY product_code
/
CREATE OR REPLACE PACKAGE loans.loan_pkg AS FUNCTION outstanding(p_loan NUMBER) RETURN NUMBER; END loan_pkg;
/
CREATE OR REPLACE PROCEDURE loans.proc_recalc_schedule(p_loan NUMBER) AS BEGIN NULL; END;
/
INSERT INTO loans.loan_accounts
  SELECT 1000 + LEVEL, 500 + MOD(LEVEL, 150),
         CASE MOD(LEVEL, 3) WHEN 0 THEN 'HOME' WHEN 1 THEN 'AUTO' ELSE 'PERSONAL' END,
         'BR000' || (1 + MOD(LEVEL, 3)), LEVEL * 25000.50, 8.5 + MOD(LEVEL, 5) / 4,
         DATE '2024-01-01' + LEVEL + 0.5,               -- disbursed at 12:00
         'ACTIVE', 'ABCDE' || LPAD(LEVEL, 4, '0') || 'F', LEVEL
  FROM dual CONNECT BY LEVEL <= 400
/
INSERT INTO loans.repayment_schedule
  SELECT l.loan_id, n.n, ADD_MONTHS(DATE '2024-02-05', n.n), ROUND(l.principal_amt / 12, 2)
  FROM loans.loan_accounts l CROSS JOIN (SELECT LEVEL AS n FROM dual CONNECT BY LEVEL <= 12) n
/
COMMIT
/
