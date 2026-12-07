# Decisions

Every decision records why it was made and what was rejected. Add new entries at the end
of the relevant table using [the template](docs/decisions/TEMPLATE.md) for anything that
needs more than a row. Never delete an entry: mark it **Superseded by Bn** instead.

Numbering: **B** = base infrastructure. Decisions carried from the earlier investment
project keep their original numbers (A, S, I, X, C, R) and are referenced, not copied,
until the investment agent is built.

Status: **Agreed** (Chris has approved) · **Proposed** (awaiting review) · **Superseded**

## Hosting and configuration

| # | Decision | Why | Rejected alternative | Status | Date |
|---|---|---|---|---|---|
| B1 | Mac mini (M6, 32 GB, 256 GB) is primary compute; OCI is watchman, backup site, stable outbound address and secret store | OCI's Always Free Arm allowance was halved to 2 OCPU / 12 GB in 2026, too small for model serving; the Mac has 32 GB of unified memory at 170 GB/s | OCI as primary host (the earlier project's shape) | Proposed | 2026-12-06 |
| B2 | Ansible configures both the Mac and OCI Linux hosts | One tool for both; widely used in enterprises; testable | nix-darwin (powerful, steep learning curve, Mac only); shell scripts (hard to test and make idempotent) | Proposed | 2026-12-06 |
| B3 | OpenTofu provisions OCI resources | Open-source licence; works with the OCI provider | Terraform (licence change to BSL); OCI Resource Manager (dropped with the earlier deployment) | Proposed | 2026-12-06 |
| B10 | Colima runs agent containers; models run natively on macOS | Free and open source; a Linux container cannot reach the Mac's GPU | Docker Desktop (licence terms, heavier); OrbStack (closed source); Apple's `container` tool (young, revisit later) | Proposed | 2026-12-06 |
| B15 | The Mac runs on Wi-Fi; the OCI watchman treats a dropout as an outage | Chris's setup; a cable is preferable for an always-on host and can be added later | Wired Ethernet now (not available) | Agreed | 2026-12-06 |
| B19 | OCI tenancy stays in London (`uk-london-1`) on Pay As You Go, with a $1 budget tripwire | Home region can never change; PAYG reportedly exempts instances from idle reclamation; any spend means drift | Free-only account (idle reclamation risk); new tenancy in another region | Agreed | 2026-12-06 |

## Network, secrets and identity

| # | Decision | Why | Rejected alternative | Status | Date |
|---|---|---|---|---|---|
| B4 | Tailscale mesh joins all hosts; no inbound ports at home or on OCI | Outbound-only connections; free Personal plan; access policy as code with built-in tests | Port forwarding on the home router; hand-managed WireGuard | Proposed | 2026-12-06 |
| B5 | OCI Vault is the single store of record for runtime secrets | Free at this scale, HSM-backed, every read audited for 365 days; instance principals mean no key file on OCI hosts | macOS Keychain alone (no audit, Mac only); SOPS-encrypted files in git (a second copy of every secret, breaks X6) | Proposed | 2026-12-06 |
| B6 | Agent identity is rooted in a Secure Enclave key on the Mac, issuing one-hour certificates | Keys cannot leave the machine; short lifetimes make revocation simple | SPIRE from day one (deferred, not rejected: macOS attestor unconfirmed, extra server); static API keys per agent | Proposed | 2026-12-06 |
| B7 | Envoy + Open Policy Agent + LiteLLM form the inline appliance | One audited front door for model calls, outbound web and secret use; hostname allow-lists per agent; recognised enterprise pattern | A home-made Python proxy; agents calling the internet directly | Proposed | 2026-12-06 |
| B16 | Bitwarden (free plan) holds account recovery codes, with a paper copy | Open source, free, cross-platform; Chris had no password manager | Apple Passwords (Apple-only); no manager (recovery codes would end up in files) | Proposed | 2026-12-06 |

## Monitoring and models

| # | Decision | Why | Rejected alternative | Status | Date |
|---|---|---|---|---|---|
| B8 | OpenTelemetry everywhere; Prometheus, Loki and Grafana on the Mac | Vendor-neutral; aligns with ServiceNow AI Control Tower's agent observability (Traceloop) | Grafana Cloud free tier (data leaves the platform, usage caps) | Proposed | 2026-12-06 |
| B9 | A watchman on OCI monitors the Mac, and the Mac monitors OCI | A host cannot report its own death | Monitoring on the Mac only | Proposed | 2026-12-06 |
| B11 | vllm-metal serves local models | Real vLLM on Apple Silicon: OpenAI-compatible API, paged attention, MLX 4-bit and GGUF quantised models | Ollama (simpler, but not the vLLM and compression concepts being learned) | Proposed | 2026-12-06 |
| B17 | Telegram carries urgent alerts, behind a small notifier interface | Five minutes to set up; easy to swap (carries I9) | ntfy (good, self-hostable, but one more thing to run) | Agreed | 2026-12-06 |
| B18 | Data from this platform may flow to Chris's ServiceNow employee instance | Chris confirmed this is permitted (6 Dec 2026) | A Personal Developer Instance (may lack AI Control Tower) | Agreed | 2026-12-06 |

## Repository and CI

| # | Decision | Why | Rejected alternative | Status | Date |
|---|---|---|---|---|---|
| B12 | Free open-source scanners in CI alongside GitHub's native features | gitleaks, Semgrep, OSV-Scanner, Trivy, zizmor, actionlint and Scorecard cost nothing and work in any repo | Paid GitHub security add-ons | Proposed | 2026-12-06 |
| B13 | GitHub-hosted CI runners only | A self-hosted runner on the home Mac would run pull-request code on the home network | Self-hosted runner on the Mac | Proposed | 2026-12-06 |
| B14 | The repository is public | Free CodeQL, secret scanning, push protection and unlimited Actions minutes; portfolio value | Private (scanning limited to open-source tools, 2,000 CI minutes a month) | Agreed | 2026-12-06 |
| B20 | Every third-party action is pinned to a full commit SHA, and a test enforces it | Tags can be moved by an attacker; the supply chain is the realistic attack route (carries X10) | Version tags such as `@v4` | Proposed | 2026-12-06 |
| B21 | A canary test proves the secret scanner fires | A scanner that silently stopped working looks identical to a clean repo | Trusting the scanner's green tick | Proposed | 2026-12-06 |
| B22 | GitHub repository settings are managed as OpenTofu code in `infra/github`, applied from Chris's machine | Settings become reviewable, repeatable and drift-detectable; the first manual setup missed the ruleset target and left secret scanning off | Clicking in the web UI (what happened first); applying from CI (would need an admin token stored as a CI secret) | Proposed | 2026-12-06 |
| B23 | Secret scanning, push protection and Dependabot security updates are on, and only squash merges are allowed | Free on public repos; push protection stops a secret before it lands; squash keeps `main` history one commit per change | Leaving GitHub defaults (all off) | Proposed | 2026-12-06 |
| B24 | The OCI base is first applied from OCI Cloud Shell with an API key created there | Works before the Mac arrives; the private key never leaves Oracle and is deleted after bootstrap | An API key on a personal laptop; waiting for the Mac | Proposed | 2026-12-06 |
| B25 | Platform hosts sit in a private subnet behind a NAT gateway, with a service gateway for OCI services and no internet gateway | No inbound path exists; the NAT gateway gives a stable outbound address for IP-restricted broker keys (X8) | Public subnet with a reserved public IP (opens an inbound path) | Proposed | 2026-12-06 |
| B26 | The repo may contain private (RFC 1918) addresses but no public ones | Private ranges like 10.20.0.0/16 reveal nothing; network code needs them | Banning all IP addresses (blocks infrastructure code) | Proposed | 2026-12-06 |
| B35 | An Always Free Autonomous Database (26ai, Transaction Processing) holds a one-way nightly copy of the journal for APEX, Graph and OML | Reporting and analysis without touching the record or the order path; the nightly push avoids the 7-day idle stop | Reporting straight off the Mac's SQLite (no APEX, Graph or OML); a paid database | Proposed | 2026-12-06 |
| B36 | The reporting database's ACL allows only the platform NAT address; Chris reaches APEX through the watchman as a Tailscale exit node | Free tier has no private endpoint; one address keeps the list closed wherever Chris is | Adding a home address (changes, and doesn't cover his phone); open to the internet | Superseded by B38 | 2026-12-06 |
| B37 | The backups bucket uses a 30-day retention rule (created unlocked) instead of versioning | OCI forbids retention rules on versioned buckets; retention also blocks deletion; locking is irreversible so it waits for a clean run | Versioning (copies can still be deleted); locking immediately | Proposed | 2026-12-06 |

## Mac host

| # | Decision | Why | Rejected alternative | Status | Date |
|---|---|---|---|---|---|
| B27 | A hidden, non-admin `platform` account owns agent data and runs services through launch daemons; the admin account is used only for administration | A compromised agent cannot install software, change settings or read the admin's files; nobody logs in as it, so it holds no FileVault unlock token | Running everything as the admin user (one compromise owns the box); a full second login account (needs a password and a GUI session) | Proposed | 2026-12-06 |
| B28 | FileVault stays on; after a power cut the Mac is unlocked over SSH from the home network (macOS 26+) or at the keyboard | Agent data, the journal and tokens are protected if the Mac is stolen; planned update restarts unlock themselves | FileVault off so it boots unattended (anyone holding the Mac reads everything) | Proposed | 2026-12-06 |
| B29 | The Ansible playbook uses only `ansible.builtin` modules, and only `command`, never `shell` | No Galaxy collections are downloaded at run time, so the supply chain is just `ansible-core` from the hash-checked lock file | `community.general` (osx_defaults, homebrew modules): convenient, but one more unpinned download running as root | Proposed | 2026-12-06 |
| B30 | Host attestation is a standard-library Python module with an injectable command runner, run nightly as root from a root-owned copy in `/opt/agent-platform` | CI tests the judging logic against recorded outputs of a hardened and a drifted Mac; root never executes user-writable files | Shell script (hard to unit test); the full mSCP baseline now (hundreds of rules; adopt selected rules later) | Proposed | 2026-12-06 |
| B31 | Fixed resource budget on the 32 GB Mac: macOS 5 GB, local models 16 GB, Colima VM 9 GB and 8 CPUs | Models run natively and need predictable memory; a fixed VM size means overnight backtests cannot starve them | Letting containers and models compete for memory (swapping on a 256 GB SSD wears it and stalls both) | Proposed | 2026-12-06 |
| B32 | The Mac reaches OCI's fixed address through two proxies on the watchman, on separate tailnet ports: 3128 for Trading 212 only, 3129 for the reporting database only. The appliance sends only the execution agent's broker calls to 3128 | Only the traffic that needs the fixed address leaves through OCI, and each proxy has a one-host allow-list; the policy test proves the ports stay separate | A Tailscale exit node on the watchman (sends all of the Mac's traffic through OCI and cannot tell agents apart) | Proposed | 2026-12-06 |
| B33 | The Tailscale policy is OpenTofu code in `infra/tailscale`, applied from the Mac with an OAuth client scoped to the policy file only, and tested twice: an offline evaluator in CI and Tailscale's own tests at plan time | No credentials in CI; access changes are reviewed and fail a test unless the expected matrix changes too | GitOps GitHub Action with a stored OAuth secret (a credential in CI); clicking in the admin console | Proposed | 2026-12-06 |
| B34 | Servers join the tailnet with tags (`tag:mac`, `tag:watchman`) owned only by admins; Chris's own devices are matched with `autogroup:admin` and no grant targets them | Tagged devices do not expire and are not tied to a person; no email address goes in the public repo; a compromised server cannot reach Chris's laptop or phone | Per-user grants naming an email address (personal data in a public repo) | Proposed | 2026-12-06 |
| B38 | The watchman (2 OCPU / 12 GB Arm, private subnet) runs two single-purpose squid proxies bound to its tailnet address: 3128 for Trading 212 only, 3129 for the reporting database only; it reads its Tailscale auth key from Vault with its instance identity | Matches the tailnet policy (B32): no exit node, so no general route out; each port can reach exactly one service through the fixed NAT address | Tailscale exit node (any traffic could leave via the broker address); auth key in instance metadata (readable by anyone who can read the instance) | Proposed | 2026-12-06 |
| B39 | The journal is one SQLite file in the platform user's data directory: append-only (triggers refuse UPDATE and DELETE), hash-chained with SHA-256, and every event names the agent identity that wrote it | The system of record must show if history was changed, even by someone with file access; SQLite is free, needs no server, and backs up as one file | PostgreSQL in a container (another service to run and back up); a plain table without a hash chain (silent edits go unnoticed) | Proposed | 2026-12-06 |
| B40 | Every service on the Mac listens on 127.0.0.1; only Grafana (3000) and node metrics (9100) are published to the tailnet, with `tailscale serve`, and the Tailscale policy decides who reaches them | One place opens a port, and it is identity-aware; the attestation's listener check stays strict | Binding services to all interfaces and relying on the macOS firewall (one mistake exposes them on the home Wi-Fi) | Proposed | 2026-12-06 |
| B41 | The Mac posts a heartbeat to the watchman every 60 seconds with only the time, the last attestation result and the journal's head sequence; the watchman alerts on 5 minutes of silence, a failed attestation, or the sequence going backwards | A host cannot report its own death (B9); a missing, stale or unreadable attestation is reported as a failure, never as silence | The watchman scraping the Mac only (cannot tell "Mac down" from "attestation broken"); a third-party uptime service (data leaves the platform) | Proposed | 2026-12-06 |
| B42 | Container images are pinned by tag and digest, run with all capabilities dropped, no new privileges, memory limits, read-only host mounts, and never the Docker socket | A tag can be moved to a different image; least privilege for every container; tests enforce all of it | Tags only (`grafana/grafana:13.3.2`); default container privileges | Proposed | 2026-12-06 |
| B45 | The Mac's dead-man's switch runs on the watchman: a standard-library Python service on tailnet port 9101 that alerts to Telegram once per state change (5 minutes of silence, failed attestation, journal sequence going backwards), with recovery messages; Telegram credentials come from Vault via instance identity into a systemd credential | Only an outside host can notice the Mac is down; per-change alerts keep urgent alerts near zero (I10); no PyPI dependencies on the host; a sandboxed throwaway user | Uptime Kuma or Healthchecks.io (another service to run, or data leaving the platform); alerting every minute while down | Proposed | 2026-12-06 |
