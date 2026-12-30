# agent-platform

A small platform for running AI agents safely at home, built to learn how such a platform should be
designed. A handful of agents read, check, test and report. None of them is trusted: each has its own
short-lived identity, and everything it asks for passes one gateway that can refuse it.

It runs on one Mac mini, with a small free allowance in Oracle Cloud that watches the Mac, keeps the
backups and holds the secrets. A model on the Mac does most of the reading and writing. Claude is
kept for the few judgements that need it, under a $5 monthly limit.

The first real job is a cautious investment process on a practice account. The agents and what each
may reach are listed in [config/agents.yaml](config/agents.yaml).

> Not financial advice. This is a learning project with deliberately tiny stakes.
>
> Not tax advice either: [tax_check](src/agent_platform/tax_check.py) only raises a heads-up
> when an action might have a UK tax consequence (ISA limits, leaving the ISA, gains or
> dividends outside it), from the thresholds in [config/uk_tax.yaml](config/uk_tax.yaml).

## Principles

Thirteen, written once in [config/principles.yaml](config/principles.yaml) (B416). This list is made
from that file.

<!-- principles:start (made from config/principles.yaml by agent_platform.principles) -->

**Safety**

1. **No agent is trusted to limit itself.** Everything an agent asks for passes one gate, which decides by who is asking and what for.
2. **When in doubt, no.** A missing answer, a failed check or a broken part refuses the action.
3. **Every agent has its own short-lived identity and the least access its job needs.** An agent's pass lasts an hour, names only that agent, and a new agent starts switched off.
4. **A stop that always works.** Any agent or check can pull it, and only the owner can release it.
5. **Nothing listens to the internet.** Neither the Mac nor the cloud accepts a connection from outside the private network.
6. **Secrets have one master copy.** Working copies exist only where a job needs them, and agents never see them.

**Evidence**

7. **Watched from outside, and tested by attack.** No machine reports its own death, and a control counts only once something has tried to break it.
8. **The record cannot be quietly changed.** What every agent did is kept in a journal that only grows and shows tampering, with a copy held elsewhere.

**Change**

9. **Everything is code, reviewed and tested, and safe to publish.** The live system changes only with the owner's yes, and anything new that the sandpit can run is tried there first.
10. **Each fact is written once.** Decisions an architect would defend are recorded with what was rejected. Details live beside the code.

**Work**

11. **The cheapest capable worker does the job.** Plain code first, then the local model, then Claude. A job moves only on a test that shows all three side by side.
12. **Measure first, and optimise only what a measurement shows.** Every limit is enforced in code. Spare capacity is not a problem to be solved.

**Size**

13. **Small enough to explain.** The owner can explain every part. A part that is built twice, or cannot be explained in a page, is merged or removed.

<!-- principles:end -->

## How it is held to them

- **Decisions.** A choice an architect would have to defend is recorded with why it was made and what
  was rejected, and has a home under one principle. They are listed by principle in
  [ARCHITECTURE.md](docs/decisions/ARCHITECTURE.md). The whole record is [DECISIONS.md](DECISIONS.md),
  and smaller choices go in the [change log](docs/decisions/CHANGES.md) (B417).
- **The gate.** A test refuses a new decision that names no principle. A decision that knowingly bends
  one is written in the [risk log](config/risks.yaml) with its reason, what limits the damage and a
  date to look again, and the test refuses a risk whose date has passed (B418).
- **Proof.** Each decision points to the test that proves it, or says how a person checks it, in
  [enforcement.yaml](docs/decisions/enforcement.yaml). That file also says how far each has got:
  planned, built or running.
- **Checks on every change.** Tests, secret scanning, code and container scanning and the infrastructure
  plan must all pass before a change merges. Nothing reaches the Mac until its owner installs it there.

After changing the principles or the risk log, run `uv run python -m agent_platform.principles --write`.

## What never goes in this repo

This repository is public. It must never contain secrets, API keys, account numbers,
cloud resource identifiers (OCIDs), public IP addresses, home addresses, email rules or any
other personal data. CI blocks known secret patterns, and the tests check for forbidden
files. Real values live in OCI Vault and are injected at runtime.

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

## Where to look

| For | Look in |
|---|---|
| What each of the nine areas of the platform does today, written once | [config/domains/](config/domains) |
| What is planned, and how far each thing has got | [roadmap/items.yaml](roadmap/items.yaml) |
| What could go wrong, and what stops it | [docs/threat-model.md](docs/threat-model.md), [config/agent-threats.yaml](config/agent-threats.yaml) |
| Which models have been tried, and on what tests | [config/models.yaml](config/models.yaml) |
| Setting up the Mac, restoring from a backup, and what to do in an incident | [docs/mac-setup.md](docs/mac-setup.md), [docs/restore.md](docs/restore.md), [docs/incident-plan.md](docs/incident-plan.md) |
| Reporting a security problem | [SECURITY.md](SECURITY.md) |

On the Mac, the playbook puts the learning area at `/Users/Shared/How the platform works.html` (B181)
and a home page that links to everything there is to see at `/Users/Shared/Platform home.html` (B195).
Anything new that can be opened gets a line in [home/links.yaml](home/links.yaml) in the same pull
request, and CI refuses one that has been left out. To look at either before it is installed:

```sh
uv run python -m agent_platform.learning.build --out /tmp/learning.html && open /tmp/learning.html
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
