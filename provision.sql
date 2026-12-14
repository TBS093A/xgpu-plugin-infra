-- Run once as the database administrator in the target database via psql.
-- Supply a generated role password using the INFRA_PASSWORD environment variable.
\set ON_ERROR_STOP on
\getenv password INFRA_PASSWORD
BEGIN;
CREATE ROLE xgpu_infra LOGIN PASSWORD :'password' NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE SCHEMA xgpu_infra AUTHORIZATION xgpu_infra;
COMMIT;
