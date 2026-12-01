-- Demo SOURCE: Oracle HR subset (run as SYSTEM in FREEPDB1; statements separated by lines containing only "/").
BEGIN EXECUTE IMMEDIATE 'DROP USER hr CASCADE'; EXCEPTION WHEN OTHERS THEN NULL; END;
/
CREATE USER hr IDENTIFIED BY hr_pw QUOTA UNLIMITED ON users
/
GRANT CREATE SESSION, CREATE TABLE, CREATE VIEW, CREATE SEQUENCE, CREATE PROCEDURE, CREATE TRIGGER TO hr
/
CREATE TABLE hr.departments (
  department_id   NUMBER(4) CONSTRAINT dept_id_pk PRIMARY KEY,
  department_name VARCHAR2(30) NOT NULL,
  manager_id      NUMBER(6),
  location_id     NUMBER(4)
)
/
CREATE TABLE hr.employees (
  employee_id    NUMBER(6) CONSTRAINT emp_emp_id_pk PRIMARY KEY,
  first_name     VARCHAR2(20),
  last_name      VARCHAR2(25) NOT NULL,
  email          VARCHAR2(25) NOT NULL CONSTRAINT emp_email_uk UNIQUE,
  hire_date      DATE DEFAULT SYSDATE NOT NULL,
  salary         NUMBER(8,2) CONSTRAINT emp_salary_min CHECK (salary > 0),
  commission_pct NUMBER(2,2),
  manager_id     NUMBER(6) CONSTRAINT emp_manager_fk REFERENCES hr.employees (employee_id),
  department_id  NUMBER(4) CONSTRAINT emp_dept_fk REFERENCES hr.departments (department_id),
  bonus          NUMBER,
  bio            CLOB,
  updated_at     TIMESTAMP(6) WITH TIME ZONE
)
/
CREATE INDEX hr.emp_name_ix ON hr.employees (last_name, first_name)
/
CREATE SEQUENCE hr.employees_seq START WITH 1000
/
CREATE OR REPLACE VIEW hr.emp_details_view AS
  SELECT e.employee_id, e.last_name, d.department_name FROM hr.employees e JOIN hr.departments d
  ON d.department_id = e.department_id
/
CREATE OR REPLACE PACKAGE hr.emp_pkg AS FUNCTION headcount RETURN NUMBER; END emp_pkg;
/
CREATE OR REPLACE TRIGGER hr.update_job_history BEFORE UPDATE OF department_id ON hr.employees
FOR EACH ROW BEGIN NULL; END;
/
INSERT INTO hr.departments VALUES (10, 'Administration', NULL, 1700)
/
INSERT INTO hr.departments VALUES (20, 'Marketing', NULL, 1800)
/
INSERT INTO hr.employees (employee_id, first_name, last_name, email, hire_date, salary, department_id, bonus)
  SELECT 100 + LEVEL, 'First' || LEVEL, 'Last' || LEVEL, 'E' || LEVEL,
         DATE '2020-01-01' + LEVEL + 0.375, 1000 + LEVEL * 10, CASE WHEN MOD(LEVEL, 2) = 0 THEN 10 ELSE 20 END,
         LEVEL * 100
  FROM dual CONNECT BY LEVEL <= 107
/
COMMIT
/
