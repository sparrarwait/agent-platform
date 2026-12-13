# B106 to B109: Resource optimisation

- **Status:** Agreed (signed off 2026-12-12)
- **Date:** 2026-12-12

## Context

On 12 Dec 2026 Chris set a direction: within the available resources and the other
decisions, maximise analytics capability, so the more paper trades the better. Cloud
infrastructure should run as hot as it will go, and the Mac at about 50 to 60%.

The resources available:

| Resource | Capacity | Cost of more use |
|---|---|---|
| OCI Always Free Arm (the watchman) | 2 OCPU, 12 GB (B1, B38) | None while it stays Always Free; any spend trips B19 |
| Always Free Autonomous Database 26ai (B35) | Always Free limits; holds a one-way nightly copy of the journal | None |
| Mac mini | 32 GB split by B31: macOS 5 GB, models 16 GB, Colima 9 GB and 8 CPUs | Electricity and wear; it's on Wi-Fi with no UPS (B15, B57) |
| Claude | $5 a month in total (B50) | Every call |

Two facts shape the plan:

1. Learning data comes from the number of decisions, not the size of the stake. Paper
   trading produces decisions for free; the £30 live account (B95) mostly shows whether
   live results match paper ones.
2. The free end-of-day data (B94) sets a daily cadence. More data means more portfolios
   side by side, not more trades per portfolio.

We also checked whether Oracle's agent tooling could absorb some of the work (sources
checked 12 Dec 2026):

- **Private Agent Factory** is a separate app run with Podman that keeps its data in a
  26ai database. Marketplace installs need 8 OCPU, 16 GB and a 120 GB boot volume; the
  production install needs about 8 GB of RAM. It lists OpenAI, Gemini, OCI Generative AI,
  vLLM and Ollama, but not Anthropic, and agents are built in a visual no-code tool.
  ([FAQ](https://docs.oracle.com/en/database/oracle/agent-factory/26.4/paias/faq.html),
  [Marketplace install](https://docs.oracle.com/en/database/oracle/agent-factory/26.4/paias/install-oci-marketplace.html))
- **Select AI Agent** (`DBMS_CLOUD_AI_AGENT`) is built into Autonomous Database and needs
  no install. Agents, tools (SQL, RAG, web search, notification), tasks and teams are
  defined in SQL and PL/SQL. Select AI supports Anthropic, among other providers, using
  credentials stored in the database.
  ([Select AI Agent](https://docs.oracle.com/iaas/releasenotes/autonomous-database-serverless/2025-10-selectai-agent.htm),
  [About Select AI](https://docs.oracle.com/iaas/autonomous-database-serverless/doc/select-ai-about.html))

## Decision

- **B106:** run many paper portfolios side by side (parameter variants, model
  comparisons, one per idea under test) at a daily cadence. Never change the live
  strategy's frequency to get more data.
- **B107:** send work to the cheapest resource that can do it: idle free capacity first,
  then the Mac within its target, then paid model calls. Claude spend goes first to the
  live agent, then release-review comparisons, then ops triage. Paper portfolios use the
  local model.
- **B108:** the Mac averages 50 to 60%; OCI runs hot, but batch work there runs at the
  lowest priority with a reserved slice for the watchman's own jobs. Utilisation is
  measured and shown on a dashboard.
- **B109:** heavy analysis runs inside the Autonomous Database on the one-way copy.
  Select AI Agent waits for its own decision. Private Agent Factory is not adopted.

### Where each kind of work runs

| Work | Home | Why |
|---|---|---|
| Live agent decisions | Mac, Claude through the appliance | The only place with broker access (B47) |
| Paper portfolio decisions | Mac, local model | Free per call; the GPU is the Mac's strength |
| Nightly mechanical backtest loop (B91, B110) | Mac, from a local Parquet copy | Must keep running if OCI or the network is down |
| Large parameter sweeps (B91, B110) | OCI Always Free, lowest priority, reading the Parquet snapshots in Object Storage | CPU-bound, free, no model needed; can wait if OCI is down |
| Analysis of results (cohorts, drawdown, model comparisons) | Autonomous Database (SQL, OML, Graph) | Free, and can't touch the record |
| Release-review comparisons | Claude, within the cap | Needs the models being compared |
| Monitoring, alerting, ops digest | Mac (B99 to B104) | Already decided |

### Select AI Agent: why it's attractive, and why it waits

It is the closest thing to "agents that run on free cloud capacity". Agents there can
only see the one-way copy, so they are naturally read-only towards trading. The catch:
its model calls leave from the database to Anthropic with a key held in the database.
That bypasses the appliance (B7), the $5 cap (B50) and the registry (B47). Before it is
used we need a decision on:

- a separate Anthropic key with its own hard limit, counted inside the $5 total;
- which tools are allowed (no web search, which would be egress outside the appliance);
- how its agents are defined in the repo and reviewed, not created by hand in the
  database;
- how its calls are logged where the ops agent can see them.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Raise the live stake to get more data | The stake doesn't change the number of decisions |
| Trade the live strategy more often | It becomes a different strategy, and the free data is daily |
| Paid OCI shapes for more capacity | Any spend trips B19 |
| Private Agent Factory | Too big for Always Free or the Mac's budget, no Anthropic, agents outside the registry |
| Select AI Agent now, with its own key | A second spend and egress path that nothing watches yet |

## Consequences

- The watchman gains batch work for the first time. B58 says it is rebuilt from
  cloud-init with no SSH, so batch jobs must arrive the same way (for example a pinned
  container started by a systemd unit with `Nice=19`, a `CPUWeight` floor for the
  watchman's own units, and memory limits). That needs a design before it's built.
- Sweep inputs reach OCI as the write-once Parquet snapshots already kept in Object
  Storage (I7, B94); sweep results go back to Object Storage as Parquet and the Mac pulls
  them into the journal (B110). The journal itself never leaves the Mac except as the
  nightly one-way copy, which travels as Parquet through Object Storage (B35, B111).
- Revisit B109 when the release-review runbook or Crazy Dave's idea portfolios need more
  model capacity than the local model gives.

## Tests

Each decision's `review` entry in [enforcement.yaml](enforcement.yaml) names the tests to
add as it is built.
