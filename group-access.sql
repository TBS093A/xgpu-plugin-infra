-- Install as the Tower database owner in a shared Postgres deployment.
-- No roles or tables in the Core schema are modified.
BEGIN;
CREATE SCHEMA IF NOT EXISTS xgpu_infra_access;
REVOKE ALL ON SCHEMA xgpu_infra_access FROM PUBLIC;
CREATE OR REPLACE VIEW xgpu_infra_access.project_groups AS
 SELECT p.id AS project_id, g.id AS group_id, g.organization_id, g.name, g.admin_id
 FROM public.projects p JOIN public.groups g
 ON g.id = p.group_id AND g.organization_id = p.organization_id;
CREATE OR REPLACE VIEW xgpu_infra_access.admins AS
 SELECT id FROM public.users WHERE role IN ('ADMIN','SUPER_ADMIN') AND is_active AND NOT is_banned;
GRANT USAGE ON SCHEMA xgpu_infra_access TO xgpu_infra;
GRANT SELECT ON xgpu_infra_access.project_groups, xgpu_infra_access.admins TO xgpu_infra;
COMMIT;
