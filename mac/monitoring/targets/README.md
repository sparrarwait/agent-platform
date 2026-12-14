Prometheus reads scrape targets from JSON files here (`file_sd_configs` in
`../prometheus.yml`). Ansible writes each file once its target is deployed:

| File | Written by | Target |
|---|---|---|
| `appliance.json` | `roles/appliance`, when the appliance starts | Envoy's metrics listener, `envoy:9902` |
| `models.json` | `roles/local_models`, once the model answers | vllm-metal, `host.docker.internal:8000` |
| `watchman.json` | `roles/monitoring`, once `watchman_tailnet_ip` is set | the watchman's node exporter, port 9100 |

Until a file exists its job has no targets, so nothing alerts about a service that was
never deployed. The files are generated, so they are git-ignored.
