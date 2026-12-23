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
7. Devolve by default; escalate to Claude on purpose, with a spend cap.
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
| — | Analytics: DuckDB on the Mac, Parquet snapshots, reporting feed (B85, B110, B111) | DuckDB limits, journal copy and the nightly reporting feed built (B112); strategy sweeps in the reporting database built (B135, B147); snapshots planned |
| 10 | ServiceNow: traces and evals to the employee instance | Not started |

## Learning how it works

[learn/](learn) holds a plain-English map of the platform, journeys through it and a page on each part
(B180). To build it and open it on the Mac:

```sh
uv run python -m agent_platform.learning.build --out /tmp/learning.html && open /tmp/learning.html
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
