# Infra observability

Deploy from a pinned checkout alongside the existing Core Compose project and Infra overlay.
Use the same Compose project name throughout. Back up the deployment environment privately.
Set XGPU_OBS_DIR to the absolute path of this directory and COMPOSE_PROFILES=plugins,observability.
Append compose.observability.yml and compose.app-logs.yml (absolute paths) to COMPOSE_FILE.

1. Check `docker compose config -q`. Start `docker compose up -d prometheus alertmanager loki tempo otel-gateway`.
2. Verify readiness over the private obs network. Only Docker Forward binds to loopback (XGPU_FORWARD_PORT defaults to 24224).
3. Recreate the three plugins, then backend and frontend with `docker compose up -d --no-deps` and explicit service names. Re-register the Infra manifest through the normal admin workflow.
4. Check Prometheus /api/v1/targets and /api/v1/rules. Invoke infra.list_machines through MCP. Find the operation in Loki by service_name and fetch /api/traces/<trace_id> from Tempo. Trace propagation across Core requires Core to forward traceparent. Without OTEL_EXPORTER_OTLP_TRACES_ENDPOINT the plugin still serves /metrics.
5. For rollback restore previous image tags and overlays, recreate those five services and restore the old manifest. Stop only the observability services using the previous full file list. Keep the volumes.

Optional compose.external-logs.yml needs XGPU_AGENT_LOG and XGPU_PREVIEW_LOG from Docker inspect LogPath for standalone json-file containers. Reads new records only. Refresh paths and recreate standalone-logs after rotation or container replacement. Never mount the Docker socket.
Forwarding is asynchronous and bounded. Outages can drop logs. Filtering covers common secret patterns and URL query strings, not arbitrary sensitive data. Restrict access to all storage and networks.
Prometheus retains up to 7 days or 2 GB. Loki and Tempo target 72 hours. Alertmanager is local only. There is no public query API or dashboard here.

## Node profiles

Render infra.render_collector_profile with a trusted HTTPS gateway, bearer_auth=true, site, project_id and optionally server_id for a single host. The Compose gateway is private and unauthenticated. Remote deployments need a separate authenticated TLS ingress with tenant checks. Never expose the raw receiver. Profile labels are metadata and cannot authorize queries.

For systemd hosts use ansible/collector.yml with the xgpu_collectors inventory group. Set xgpu_collector_profile (trusted local output JSON), xgpu_collector_binary (matching otelcol-contrib 0.167.0 release), xgpu_collector_sha256 and vault-protected xgpu_otlp_token per host. Requires journalctl and systemd-journal. Verify the unit and gateway reception after rollout.
For Kubernetes create namespace xgpu-observability and Secret xgpu-otel-auth with key token through your secret manager. Apply config_map then deployment from the profile. Roll the DaemonSet after config changes. Review privileged host path access first. GPU profiles expect DCGM exporter at node IPv4 port 9400 or loopback on a VM.
Queue size is estimated in batches. Use filesystem quotas for hard byte limits. Storage retention belongs to the receiving stack.
