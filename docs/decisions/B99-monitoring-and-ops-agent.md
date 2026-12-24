# B99 to B104: Finish the monitoring, then add one ops agent

- **Status:** Agreed (signed off 2026-12-12)
- **Date:** 2026-12-12

## Context

A review on 12 Dec 2026, before the Mac arrives, compared what B8 and B9 promise with
what the repository builds.

Built (all of it goes live during Mac setup):

- Prometheus, Loki, Alloy and Grafana in Colima, pinned and on 127.0.0.1 (B8, B40, B42).
- Node exporter for the Mac's CPU, memory and disk.
- The watchman's dead man's switch: Telegram on 5 minutes of silence, a failed
  attestation, or the journal sequence going backwards, with recovery messages (B41, B45).
- Nightly attestation (B30), the $1 OCI budget tripwire (B19), and a kill switch that
  starts engaged (B49, B84).

Gaps:

1. Prometheus has no rule files and there is no Alertmanager, so nothing on the Mac can
   alert. The dead man's switch is the only working alert.
2. Grafana provisions data sources but no dashboards.
3. Prometheus scrapes only itself, Loki and the Mac's node exporter. Envoy, OPA,
   LiteLLM (spend), vllm-metal and the issuer are not watched.
4. B9's second half, the Mac watching OCI, isn't built, although the Tailscale grant
   (`tag:mac` to `tag:watchman:9100`) and the watchman's node exporter already exist.
5. B8 promises OpenTelemetry, but nothing receives or sends it.

There are no SRE or ops agents in the registry or in any design. Chris asked whether a
set of them is worth building.

## Decision

Close the gaps with plain rules first (B99 to B102). Alerting must work with every
agent switched off, so no alert depends on a model. Then add **one** ops agent (B103)
whose only write is engaging the kill switch (B104).

### Starting alert rules (B99)

| Rule | Tier | Fires when |
|---|---|---|
| Watchman silent | urgent | No successful heartbeat post and no watchman scrape for 10 minutes |
| Scrape target down | urgent | Any appliance or model target down for 5 minutes |
| Disk nearly full | urgent | Mac data volume over 90% (the SSD is 256 GB) |
| Disk filling | digest | Over 80%, or on course to fill within 7 days |
| Memory pressure | digest | More than 4 GB moved between memory and disk in an hour (the B31 budget is being broken). Memory that only sits in swap is normal |
| Claude spend | urgent at 90%, digest at 75% | LiteLLM spend against the $5 monthly cap (B50) |
| Certificates not rotating | urgent | The newest agent certificate is older than 50 minutes (they last 60) |
| Kill switch engaged | digest | The kill switch is engaged; urgent only if the ops agent engaged it |
| Reporting push missed | digest | No successful nightly push for 36 hours (the database stops after 7 idle days) |
| Envoy refusals | digest | OPA denials jump well above their weekly baseline |

The Mac's Alertmanager uses its own Telegram bot. If it shared the watchman's, a single
leaked token or revoked bot would silence both sides at once.

### The ops agent (B103, B104)

B150 settled how this was built: `ops` asks Alertmanager once a minute instead of receiving a
webhook, and its notes reach Telegram through Alertmanager. The drift check doesn't yet read
`enforcement.yaml`.

```
Prometheus / Loki / journal --(GET only, via Envoy + OPA)--> ops agent --> journal events
Alertmanager --(urgent alert webhook)--> ops agent --> triage note on Telegram
ops agent --(one route: set engaged)--> kill switch file
```

- **Daily digest.** Every `digest`-tier alert and anything unusual in the last 24 hours,
  in plain English, added to the weekly newsletter and readable in Grafana.
- **Alert triage.** When an urgent alert fires, it reads the matching logs and metrics
  and sends a short note: what probably happened, what it checked, and what Chris could
  do. The alert itself has already gone out without it.
- **Weekly drift check.** Certificate rotation, spend trend, disk trend, images whose
  digests no longer match the repo, and `review` items in `enforcement.yaml` that
  monitoring could now prove.
- **Kill switch.** It may engage the kill switch when an urgent alert points at money
  or data at risk (for example a spend spike, or the journal sequence going backwards).
  It must say why, in the journal and on Telegram. Only Chris disengages.

It does not restart containers, change configuration, run commands or reach the
internet. Those would need the Docker socket (forbidden by B42) or a shell, and would
make the ops agent the most powerful identity on the Mac.

It uses the local model for the digest and drift check, and Claude only for triage, so
$1 of the $5 monthly cap is plenty.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| A set of specialist SRE agents (triage, capacity, security, cost) | One Mac and one watchman don't produce enough work to split; each agent is another identity, budget and prompt to secure |
| Auto-remediation | Needs the Docker socket or a shell; a wrong restart during an incident can lose the evidence |
| Grafana's built-in alerting | Rules live in Grafana's database instead of pull requests |
| Alerts routed through the watchman's notifier | If the watchman is down, the alert that says so has nowhere to go |
| No ops agent | Fine at first, but digests and triage are where a model saves Chris real time |

## Consequences

- One new container (Alertmanager), one new Vault secret (the Mac's Telegram token), and
  one new registry entry.
- The OPA policy gains read routes to Prometheus and Loki for one agent, and one
  write route to the kill switch. These are the only new paths through the appliance.
- Order of work: B101 and B102 (scrape), then B99 (rules and Alertmanager), then B100
  (dashboards), then B103 and B104 once the appliance has carried real traffic.
- Open question to check when building: whether the pinned LiteLLM image exposes spend on
  `/metrics` without its database. If not, the spend rule reads the Anthropic usage that
  LiteLLM logs instead.
- Revisit if a second host joins, or if the ops agent's notes are wrong often enough to
  be ignored.

## Tests

Each decision's `review` entry in [enforcement.yaml](enforcement.yaml) names the tests
to add as it is built. Before then, a person checks that no alert depends on the ops agent.
