# agent-platform

A multi-agent learning platform: an investment strategy orchestrator, news, email and
newsletter agents, built on a Mac mini (primary compute) and Oracle Cloud Always Free
(watchman, backups, secret store, stable outbound address).

Claude is the top-level intelligence. As much work as possible is devolved to local,
compressed models served with vLLM on Apple Silicon.

> Not financial advice. This is a learning project with deliberately tiny stakes.
>
> Not tax advice either: [tax_check](src/agent_platform/tax_check.py) only raises a heads-up
> when an action might have a UK tax consequence (ISA limits, leaving the ISA, gains or
> dividends outside it), from the thresholds in [config/uk_tax.yaml](config/uk_tax.yaml).

## Principles

1. Everything is code, and code is tested.
2. Fail closed: a failed check refuses the action.
3. A credential lives in exactly one place. Agents never hold raw secrets.
4. No standing inbound access, at home or in the cloud.
5. Every agent has a cryptographic identity and narrow authority.
6. Watch from outside: the Mac and OCI monitor each other.
7. Local models read, sort and summarise; code scores; Claude makes only the few judgement calls, under
   a spend cap. A job moves off Claude once a local model does as well on the same test (B215).
8. Record every decision with the alternatives rejected ([DECISIONS.md](DECISIONS.md)).
9. Enforce and optimise at every level, at all times: every limit is checked in code that fails
   closed, and every resource (context, tokens, spend, compute) is measured and used deliberately (B120).

## What never goes in this repo

This repository is public. It must never contain secrets, API keys, account numbers,
cloud resource identifiers (OCIDs), public IP addresses, home addresses, email rules or any
other personal data. CI blocks known secret patterns, and the tests check for forbidden
files. Real values live in OCI Vault and are injected at runtime.

## Build plan

The [day one readiness playbook](docs/day-one-playbook.md) sets the order these go live in, through to the investment framework, each in a deploy, test, repair, deploy loop.

How far each decision has got (planned, built or deployed) is recorded per decision in
[enforcement.yaml](docs/decisions/enforcement.yaml), and the compliance report shows which
controls are running rather than only designed.

| # | Increment | Status |
|---|---|---|
| 0 | Repo foundation: CI security pipeline, decision log, hygiene tests | Done; repository settings applied by hand on 13 Dec 2026, adopted by `infra/github` on setup day |
| 1 | Mac base: Brewfile, Ansible, hardening, attestation tests ([setup day](docs/mac-setup.md)) | Deployed 22 Dec 2026 |
| 2 | Private network: Tailscale with ACL tests ([infra/tailscale](infra/tailscale)) | Deployed 22 Dec 2026 |
| 3 | OCI base: OpenTofu, no ingress, budget tripwire, Vault | Deployed 22 Dec 2026 |
| 4 | Secrets: Vault as store of record, rotation drill | The Mac reads its secrets from the Vault; rotation drill not started |
| 5 | Monitoring: OpenTelemetry, Grafana stack, dead-man's switch, Telegram | Deployed 22 Dec 2026; the ops agent (B103, B104) live since 23 Dec 2026 |
| 6 | Agent identity v1: Secure Enclave root, one-hour certificates | Deployed 22 Dec 2026 |
| 7 | Inline appliance v1: Envoy, OPA, LiteLLM, kill switch | Deployed 22 Dec 2026; carries the ops agent's traffic since 23 Dec 2026 |
| 8 | Local models: vllm-metal, quantisation comparison | Deployed 22 Dec 2026; 4-bit kept after the comparison |
| 9 | Backups and restore drill ([restoring](docs/restore.md)) | Deployed 22 Dec 2026; restore drill passed |
| — | Analytics: DuckDB on the Mac, Parquet snapshots, reporting feed (B85, B110, B111) | DuckDB limits, journal copy and the nightly reporting feed built (B112); strategy sweeps running in the reporting database (B135, B147); snapshots planned |
| 10 | ServiceNow: traces and evals to the employee instance | Not started |

## How it works

Every part, in plain English. The same words make the learning area (B180), an interactive map with a
page on each part, journeys through the platform and questions to test yourself. To change a part's
description, edit [learn/map.yaml](learn/map.yaml) and run
`uv run python -m agent_platform.learning.build --readme`.

<!-- learn:start (made from learn/map.yaml by agent_platform.learning.build) -->

**On the Mac**

| Part | What it does | Without it |
|---|---|---|
| [Monitoring](learn/components/monitoring.yaml) | Measures everything on the Mac, keeps the logs, draws the Grafana dashboards and raises the alarm when a number looks wrong. | Things would break quietly, and you would find out when something was missing. |
| [Agents](learn/components/agents.yaml) | Small programs that each do one job, using a model when judgement is needed. Each runs in its own sealed box (a container) with no way out except the gateway. | There would be nothing to do the work. Everything else here exists to help the agents or to limit them. |
| [Gateway](learn/components/gateway.yaml) | The only door out for the agents. It checks who is asking and whether that is allowed, then passes the request on or refuses it. | Each agent would have to police itself, and one bad answer from a model could reach the internet, your money or your secrets. |
| [Journal](learn/components/journal.yaml) | The permanent record of what every agent did. Entries can be added but never changed, and each one is locked to the one before it, so tampering shows. | You couldn't prove what happened or why, and the agents would have no memory between runs. |
| [Identity](learn/components/identity.yaml) | Gives each agent a pass (a certificate) that lasts 60 minutes. The key behind every pass is sealed inside the Mac's own chip and can't be copied out. | The gateway couldn't tell one agent from another, so it couldn't give them different rights. |
| [Local model](learn/components/local-model.yaml) | A smaller AI model running on the Mac itself. It costs nothing per question and nothing leaves the house, so it does most of the reading and writing. | Every question would go to Claude, and the $5 a month would run out quickly. |
| [Scheduled jobs](learn/components/jobs.yaml) | Plain programs that run at set times, with no AI in them. They make backups, copy data to Oracle, fetch secrets and share prices, check the Mac's own security, and look for known flaws in the software we use. | Backups and checks would depend on someone remembering them. |
| [Front desk](learn/components/services.yaml) | The few things an agent may ask the Mac itself to do, which are to write in the journal, send you a note, or turn the kill switch on. In the code it is called platformd. | Agents would need direct access to the Mac's files, which is far more than they need. |
| [The Mac's locks](learn/components/mac-locks.yaml) | The Mac's own protection, which includes an encrypted disk, no remote login, and a separate account that runs the platform with no administrator rights. | Anyone who got into the Mac could walk around every other control. |

**In Oracle's data centre**

| Part | What it does | Without it |
|---|---|---|
| [Storage](learn/components/backups.yaml) | Locked storage in Oracle's London data centre. Backups there can't be deleted for 30 days, even by an administrator. | One failed disk or one theft would lose the record. |
| [Reporting database](learn/components/reporting.yaml) | A nightly copy of the journal in Oracle's database. It feeds the reports you read, and tests strategy ideas on past prices. | Heavy analysis would compete with the agents for the Mac. |
| [Watchman](learn/components/watchman.yaml) | A small computer in Oracle that expects to hear from the Mac every minute and messages you if it goes quiet. It also gives the platform one fixed address for the broker. | If the Mac died, the thing that should tell you would have died with it. |
| [Vault](learn/components/vault.yaml) | The one master copy of the keys and passwords the platform uses. The Mac fetches working copies, and agents don't see them. The one exception is the practice trading key. | Secrets would end up scattered through files, with no single place to replace them. |

**Outside**

| Part | What it does | Without it |
|---|---|---|
| [Websites](learn/components/websites.yaml) | The few sites an agent may read. Each agent has its own short list, and anything off the list is refused. | The news agent would have nothing to read. |
| [Claude](learn/components/claude.yaml) | The strongest model, kept for the decisions that matter. It is paid for by use, with a $5 monthly limit. | The harder judgements would fall to the local model, which made mistakes in its tests. |
| [Trading 212](learn/components/trading212.yaml) | The broker. Only one agent may reach it, and today only the practice account, to check that it matches our own record. | The investment side would stay on paper. |
| [Telegram](learn/components/telegram.yaml) | How something urgent reaches your phone. Anything that can wait stays in Grafana. | You would only learn about a problem when you next looked. |

**What it all rests on**

| Part | What it does | Without it |
|---|---|---|
| [The code, on GitHub](learn/components/repo.yaml) | Everything on this map is built from files on GitHub. A change is proposed, tested and merged there, then installed on the Mac by a playbook, which is a script that sets the machine up the same way every time. | No one could say for certain how the platform was set up, or rebuild it. |
| [The private network](learn/components/network.yaml) | An encrypted private network, Tailscale, that joins the Mac, your devices and Oracle. Nothing at home or in Oracle listens to the open internet. | Something would have to be opened to the internet, and anyone could knock on it. |

<!-- learn:end -->

The playbook puts the learning area on the Mac as `/Users/Shared/How the platform works.html` (B181).
To look at a change before it is installed:

```sh
uv run python -m agent_platform.learning.build --out /tmp/learning.html && open /tmp/learning.html
```

## Finding everything

The home page links to all there is to see: the latest from each agent, the reports, the dashboards,
the guides and the accounts. The playbook puts it on the Mac as `/Users/Shared/Platform home.html`
(B195). Anything new that can be opened gets a line in [home/links.yaml](home/links.yaml) in the same
pull request, and CI refuses one that has been left out. To look at a change before it is installed:

```sh
uv run python -m agent_platform.home.build --out /tmp/home.html && open /tmp/home.html
```

## Standards

NIST and NCSC controls (CSF 2.0, SSDF, SP 800-53, AI RMF, Cyber Essentials, Cloud Security
Principles, the UK AI Cyber Security Code of Practice) are mapped to the decisions and tests that
meet them in [docs/compliance/controls.yaml](docs/compliance/controls.yaml). The
[compliance report](docs/compliance/REPORT.md) lists the gaps; CI keeps it current. After
changing the map, run `uv run python -m agent_platform.compliance`.

## Working on it

```sh
uv sync                 # install dev dependencies
uv run pytest           # run the tests
pre-commit install      # run secret scanning before every commit
```

The canary test needs `gitleaks` on your PATH (`brew install gitleaks`); it is skipped
locally if missing and always runs in CI.
