-- Demo TARGET for the Oracle HR source (stands in for AlloyDB / Cloud SQL / Aurora PostgreSQL).
DROP SCHEMA IF EXISTS hr CASCADE;
CREATE SCHEMA hr;
CREATE TABLE hr.departments (
  department_id   smallint CONSTRAINT dept_id_pk PRIMARY KEY,
  department_name varchar(30) NOT NULL,
  manager_id      integer,
  location_id     smallint
);
CREATE TABLE hr.employees (
  employee_id    integer CONSTRAINT emp_emp_id_pk PRIMARY KEY,
  first_name     varchar(20),
  last_name      varchar(25) NOT NULL,
  email          varchar(25) NOT NULL CONSTRAINT emp_email_uk UNIQUE,
  hire_date      date NOT NULL DEFAULT CURRENT_DATE,      -- DEFECT: Oracle DATE time-of-day dropped
  salary         numeric(8,2),                            -- DEFECT: CHECK salary > 0 missing
  commission_pct numeric(2,2),
  manager_id     integer CONSTRAINT emp_manager_fk REFERENCES hr.employees (employee_id),
  department_id  smallint CONSTRAINT emp_dept_fk REFERENCES hr.departments (department_id),
  bonus          bigint,                                  -- unconstrained NUMBER -> bigint (profile it)
  bio            text,
  updated_at     timestamptz(6)
);
CREATE INDEX emp_name_ix ON hr.employees (last_name, first_name);
CREATE SEQUENCE hr.employees_seq START WITH 1000;
CREATE VIEW hr.emp_details_view AS
  SELECT e.employee_id, e.last_name, d.department_name FROM hr.employees e
  JOIN hr.departments d ON d.department_id = e.department_id;
-- DEFECT: trigger update_job_history not converted
INSERT INTO hr.departments VALUES (10, 'Administration', NULL, 1700), (20, 'Marketing', NULL, 1800);
INSERT INTO hr.employees (employee_id, first_name, last_name, email, hire_date, salary, department_id, bonus)
SELECT 100 + g, 'First' || g, 'Last' || g, 'E' || g, date '2020-01-01' + g, 1000 + g * 10,
       CASE WHEN g % 2 = 0 THEN 10 ELSE 20 END, g * 100
FROM generate_series(1, 107) g;
