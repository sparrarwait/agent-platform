# Day one readiness playbook

Everything this platform deploys, in the order it goes live, from an empty Mac to the
agentic investment framework trading on Trading 212 demo, and the loop that runs after.
[Setup day](mac-setup.md) is the copy-and-paste detail for waves 1 to 4; this playbook
says what each wave deploys, how it is proven, and what to do when reality disagrees with
the plan. It will.

"Day one" is a sequence, not a calendar day. Waves 1 and 2 fit in one long session if
nothing breaks. The investment framework (wave 6) takes weeks, because its milestones
have run-time exit tests (seven clean reconciliations, five years replayed, three months
forward-only).

## The loop: deploy, test, repair, deploy

Every wave is a list of **increments**. Each increment goes round the same loop until it
passes, and the next increment starts only when it has.

```
     DEPLOY ──► TEST ──► pass ──► mark deployed ──► next increment
       ▲          │
       │          └──► fail ──► REPAIR
       │                        (log it, fix it in a PR, CI green, merge)
       └────────────────────────────┘
```

1. **Deploy** the smallest unit that can be tested: one Ansible role, one `tofu apply`,
   one agent. Always from code (the playbook, OpenTofu, a merged PR), never by hand, so
   the redeploy is the same action.
2. **Test** with the increment's checks below. Automated checks first (attestation,
   `oci-attest.sh`, pytest, evals), then the live checks only the real system can answer.
3. **Repair** on failure: engage the kill switch if anything agent-facing is running,
   write the failure in the [reality log](#reality-log), fix it on a branch, get CI green,
   merge.
4. **Deploy again** from the merged code, and test again. An increment passes only on a
   clean run from merged code, which also proves the deploy can be repeated.

Rules for the loop:

- **Three failed loops on one increment means stop.** Reality is saying the design is
  wrong, not the code. Write down what you learned, decide (a new decision if it changes
  one), then resume.
- **Progress is decisions marked `deployed`.** When an increment passes, change the
  `state` of the decisions it proves to `deployed` in
  [enforcement.yaml](decisions/enforcement.yaml) and run
  `uv run python -m agent_platform.compliance`. On 13 Dec 2026 that was 8 of 86.
- **The kill switch is step one of every incident.** `killswitch on`, then look.
- **Wave gates are go/no-go.** Never start a wave with a red gate behind you, and never
  start investment agents (wave 6) without waves 1 to 5 green.

## Before the day

- [ ] **Expect the first Ansible run to fail.** CI runs on Linux, so the Mac playbook has
      only been syntax-checked. Budget an extra hour for wave 1, and run the `--check
      --diff` dry run from [setup day step 5](mac-setup.md#5-run-the-bootstrap) first.
- [ ] **Two Telegram bots created** with @BotFather: the watchman's and the Mac's own
      (B99), so one leaked or revoked token never silences both. Tokens and your chat ID
      in Bitwarden. Wave 2 cannot pass without them.
- [ ] **Accounts open:** Tailscale; OCI in `uk-london-1` on Pay As You Go (B19);
      Trading 212 **Practice** account; an Anthropic workspace with a $5 limit (B50);
      Bitwarden app signed in.
- [ ] **OCI signing gap accepted on paper.** OCI API keys must be RSA and the Secure
      Enclave holds only P-256, so the Mac's Vault key is an RSA-3072 software key on the
      FileVault disk (B59, B61). Wave 5's threat model names it as an accepted risk.
## Your actions when the Mac arrives

The things only you can do, in order. Everything else is the playbook, OpenTofu or
Claude. Each line names the [setup day](mac-setup.md) step with the commands; where it
says *paste to Claude*, Claude turns the output into a pull request and you merge it.

1. **Unbox and set up macOS** with the admin account, a long password in Bitwarden, and
   iCloud kept away from the disk (step 1). Install every update (step 2).
2. **Turn on FileVault** and keep the recovery key on paper and in Bitwarden only
   (step 3). Set the screen lock to 5 minutes, password immediately (step 4).
3. **Run the bootstrap** and type your password when asked; do the `--check --diff` dry
   run first and expect the first real run to need a fix (step 5). *Paste any failure
   to Claude.*
4. **Prove the attestation catches drift** (step 6).
5. **Apply the GitHub settings** with your token (step 7).
6. **Join Tailscale**: approve the Mac in the admin console (step 8).
7. **OCI part 1** from Cloud Shell or the Mac, signed in as you (step 9).
8. **Create the five Vault secrets** by pasting each value from Bitwarden: the watchman's
   Tailscale key, both Telegram bots (`telegram-alerts` and `mac-telegram-alerts`),
   the Trading 212 Practice key and the $5 Anthropic key (step 10).
9. **OCI part 2**, the watchman (step 11). Check `tailscale status` shows it.
10. **Connect the Mac to Vault**: apply its public key, put the three OCIDs in
    `host_vars`, re-run the playbook, and expect `Delivered 4 secret file(s).` (step 12).
11. **Monitoring**: publish Grafana and metrics with `tailscale serve`, save the Grafana
    password in Bitwarden, open Grafana on your phone, then send the two test alerts:
    the urgent one must reach Telegram and the digest one must not (step 13).
12. **Create the root of trust** with the Secure Enclave and add the watchman's tailnet
    address to `host_vars`. *Paste the public key to Claude* so it is pinned in the repo.
    Check the watchman target is up in Prometheus (step 14).
13. **Compare the two local models.** *Paste the report to Claude*; merge the PR that
    makes the winner the default (step 15).
14. **Pull the power cable** for ten seconds, unlock FileVault at the keyboard, and
    check Telegram got "Mac down" and the recovery (step 16).
15. **Run the final checks** (step 17) and *paste the results to Claude*: they go in the
    [reality log](#reality-log), and every increment that passed moves its decisions to
    `deployed`.

Leave the kill switch **engaged** throughout. No agent runs on setup day.

## What gets deployed

The whole inventory, by wave. "Built" means code and tests are merged and waiting for the
real host; "planned" means agreed but not written yet, so that increment starts with a
build.

| Wave | Increment | Decisions | Today |
|---|---|---|---|
| 1 Infrastructure | 1.1 Mac base and hardening | B2, B27 to B31, B56 | built |
| | 1.2 GitHub settings | B22, B23 | deployed |
| | 1.3 Tailscale policy and devices | B4, B33, B34 | deployed |
| | 1.4 OCI base, Vault, watchman | B3, B5, B19, B25, B37, B38, B58, B60, B96 | deployed |
| | 1.5 Mac reads Vault | B59, B61, B80 | deployed |
| | 1.6 Provider lock files committed | B3, B22 | deployed |
| 2 Monitoring | 2.1 Mac stack published to the tailnet | B8, B40 | built |
| | 2.2 Heartbeat and dead-man's switch to Telegram | B17, B41, B45 | deployed |
| | 2.3 Power cut recovery | B57 | built |
| | 2.4 Alertmanager, urgent and digest tiers | B99 | deployed |
| | 2.5 Mac watches OCI | B9, B102 | deployed |
| | 2.6 Watchman watches the Mac's alerting | B142 | deployed |
| 3 OCI capabilities | 3.1 Backups and the restore drill (increment 9) | B37, B39, B132, B133 | deployed |
| | 3.2 Broker proxy and stable outbound address | B32, B38, B51 | deployed |
| | 3.3 Reporting database and the nightly Parquet copy | B35, B111, B112 | deployed |
| | 3.4 OCI batch capacity in use | B107 to B110, B134, B135, B137 to B139 | planned |
| 4 Platform core and SRE | 4.1 Root of trust and issuer | B6, B46, B83, B105 | deployed |
| | 4.2 Appliance with the kill switch engaged | B7, B42, B48 to B50, B82, B84 | deployed |
| | 4.3 Local model and the 4-bit versus 8-bit comparison | B10, B11, B31, B52 to B55 | deployed |
| | 4.4 Dashboards and appliance metrics | B100, B101 | deployed |
| | 4.5 `ops` agent | B47, B103, B104, B150, B151 | deployed |
| | 4.6 Hourly log check and causes for smaller alerts | B152, B153 | planned |
| | 4.7 Test cases for `ops` | B170 to B174 | deployed, except B173 |
| 5 Security check | 5.1 Threat model and incident plan | B6, B59, B155 to B157 | deployed |
| | 5.2 Compliance report shows what is really deployed | B62, B97 | deployed |
| 6 Investment framework | 6a M0 skeleton: venues, reconciliation, journal | A1 to A10, B39, B128 to B131, B160 to B163 | built |
| | 6b M1 market data and the backtest venue | B85, B94, B110, I7 | partly built |
| | 6c M2 screen, sizing, gate, paper trading | B90 to B93, B98, B106, B190 to B194, S1 to S15, X4 | partly built |
| | 6d M3 agents choose from the shortlist, forward-only | B90, B91, S8 | planned |
| 7 Supporting agents | `news`, the weekly digest | B165, B166, B167, B168, B169 | built |
| | `crazy-dave`, the strategy hunter | B200 to B203 | built |
| | `architecture-scout`, the map of the field | B210 to B214 | built |
| | The model registry, its tests, `model-scout` and model trials | B215 to B219 | built |
| | `analyst`, behind the roadmap's Analyse button | B268, B269 | built |
| | `newsletter`, more SRE agents | none agreed yet | planned |
| 8 The loop | Fitness functions, optimise, recurse | | not started |

## Wave 1: Pure infrastructure

Setup day [steps 1 to 12](mac-setup.md), in that order: Tailscale and the Vault secrets
must exist before the watchman boots.

| Increment | Deploy | Test (passes when) |
|---|---|---|
| 1.1 Mac base | `./mac/bootstrap.sh` (steps 1 to 6) | Attestation prints `All checks passed.`; the step 6 drift test fails then recovers |
| 1.2 GitHub | `tofu apply` in `infra/github` (step 7) | Secret scanning, push protection and Dependabot on; `tofu plan` clean |
| 1.3 Tailscale | `tofu apply` in `infra/tailscale`, Mac joins (step 8) | Only `tag:mac` and your own devices on the tailnet; ACL tests pass at plan time |
| 1.4 OCI | Apply in two parts with the secrets between (steps 9 to 11) | `oci-attest.sh` all PASS; watchman in `tailscale status` within 10 minutes; $1 budget set |
| 1.5 Vault to Mac | Public key applied, playbook re-run (step 12) | `secrets.log` says `Delivered 4 secret file(s).` |
| 1.6 Lock files | `tofu providers lock -platform=darwin_arm64 -platform=linux_amd64` in all three roots | Three `.terraform.lock.hcl` files merged; the SR-3 gap closes in the compliance report |

**Gate 1:** every increment passed on a re-run from merged code, and `tofu plan` shows no
changes in all three roots.

## Wave 2: Monitoring in place

Nothing runs unwatched. The day one minimum is 2.1 to 2.3: if the Mac dies, the watchman
tells your phone.

| Increment | Deploy | Test (passes when) |
|---|---|---|
| 2.1 Mac stack | `tailscale serve` for Grafana and metrics (step 13) | Grafana opens from your phone; Prometheus, Loki and node metrics healthy in Colima |
| 2.2 Dead-man's switch | Heartbeat on, watchman receiver running | Stop the heartbeat for 6 minutes: one Telegram alert, then one recovery message |
| 2.3 Power cut | Pull the plug (step 16) | Mac back after the FileVault unlock, attestation `true`, Telegram got "Mac down" and recovery |
| 2.4 Alertmanager | `mac-telegram-alerts` in Vault (the Mac's own bot), secrets fetch, playbook re-run | A test urgent alert reaches Telegram; a digest alert does not (`amtool alert add` with `tier=urgent`, then `tier=digest`) |
| 2.5 Mac watches OCI | `watchman_tailnet_ip` in host_vars, playbook re-run | The `watchman` target is up in Prometheus; stopping the watchman's exporter and the heartbeat for 10 minutes raises an urgent alert |
| 2.6 Watchman watches the Mac's alerting | Rebuild the watchman, then re-run the playbook | Stop Alertmanager on the Mac for 7 minutes: one Telegram message from the watchman's bot naming it, then one recovery message. Do it before the first agent goes live |

2.4 and 2.5 can follow in the loop (both passed on 22 December 2026), but until 2.5 passes a dead watchman is silent:
check `tailscale status` by hand each day and note it in the reality log.

**Gate 2:** 2.1 to 2.3 passed, and you know how you would find out the watchman is down.

## Wave 3: OCI capabilities

| Increment | Deploy | Test (passes when) |
|---|---|---|
| 3.1 Backups | Nightly journal copy to `platform-backups`, and a restore that verifies the hash chain ([restoring](restore.md)); state for every root in its bucket | A restore of last night's copy to a scratch path verifies; deleting the copy is refused by retention |
| 3.2 Broker route | Envoy's broker listener to the watchman's 3128 proxy | A test CONNECT to `demo.trading212.com` leaves from the watchman's NAT address; any other host is refused |
| 3.3 Reporting database | B35 and B111: Parquet export, bucket, load | One night's Parquet lands and loads; the database holds a copy only, nothing writes back |
| 3.4 Batch capacity | B107 to B110 jobs on OCI at lowest priority; sweeps in the reporting database (B134 to B139, monitored by B145) | Utilisation visible in Grafana; the database averages 80% CPU for three days; the $1 tripwire stays silent |

3.1 must pass before any journal entry you can't recreate (wave 6a). 3.3 starts with
the journal; price history joins it for the sweeps in 3.4 (B135).

**Gate 3:** 3.1 and 3.2 passed, on 23 December 2026.

## Wave 4: Platform core and SRE agents

| Increment | Deploy | Test (passes when) |
|---|---|---|
| 4.1 Root of trust | Setup day step 14, first half | The Secure Enclave answers the issuer with nobody logged in; `issuer.log` shows certificates |
| 4.2 Appliance | Playbook re-run, kill switch **engaged** | Envoy picks up a new certificate set within a minute; with the kill switch engaged every request is refused |
| 4.3 Local model | Setup day step 15 | The model answers from inside Colima via `host.docker.internal:8000`; comparison report pasted, winner merged |
| 4.4 Dashboards | Playbook re-run once the appliance and model are up | Four dashboards from JSON; LiteLLM spend and certificate age on screen |
| 4.5 `ops` agent | Only once 2.6 has passed. Playbook re-run, `scripts/gateway-test.sh`, `scripts/ops-test.sh check`, kill switch off, `scripts/ops-test.sh drill` ([steps](mac-setup.md#18-turn-on-the-ops-agent)) | Daily digest arrives; a test alert makes it engage the kill switch and say why; its attempt to disengage is refused; "Model requests" and the two Claude spend panels in Grafana show its calls |
| 4.6 Hourly log check | A week after 4.5 passes: build B152 and B153, then a playbook re-run | A made-up error line shows in the next digest with a reason; a digest-tier test alert is listed with a likely cause; neither reaches Telegram |
| 4.7 Test cases for `ops` | Playbook re-run ([how the cases work](decisions/B170-agent-evals.md)) | `eval-ops.log` ends with a scored run, "Agent test cases passed" in Grafana shows it, and the journal holds an `agent.eval` event |

The non-agent half of SRE (metrics, logs, alerts, the watchman) is already running from
wave 2, outside the appliance. `ops` is an agent, so it needs identity and the appliance
first (B47, B49, B103, B104), and the appliance won't start without the root of trust
(B84): that is why 4.1 and 4.2 come before 4.5. `ops` is the first agent through the whole identity and appliance path, so it proves the
platform before any agent that touches money. It is the only SRE agent agreed; more need
their own decisions (wave 7).

**Gate 4:** 4.1 to 4.5 passed, on 23 December 2026. The kill switch is off from here, because `ops` is live. 4.6 needs a week of running, so it doesn't hold up wave 5.

## Wave 5: Analysis and security check

A pause to check that what runs is what was designed, before anything acts for you.

| Increment | Deploy | Test (passes when) |
|---|---|---|
| 5.1 Threat model and incident plan | `docs/threat-model.md`: the OWASP top 10 for agentic applications against this platform, checked against Fior's capability list, with the B59 RSA key as an accepted risk; X1 (no penetration testing) and X3 (outbound monitoring) argued again for a Mac. `docs/incident-plan.md`: one page, kill switch first, for a compromised agent, a stolen Mac and a rogue order | Both merged; every incident path names who revokes what, in what order |
| 5.2 Compliance truth | Update `state` for everything proven, regenerate the report | The report's deployed column matches the live system; the count is in the reality log |

Also run the attestation and heartbeat unattended for one night with no alert you can't
explain.

**Gate 5:** both passed, and no open item in the reality log is marked "blocks agents".
Passed on 25 December 2026, after a night with no alert that couldn't be explained.

## Wave 6: Agentic investment framework

The point of the platform. It goes live in the old project's milestones, each its own
deploy, test, repair, deploy loop, because each has an exit test that only time can
pass. The carried decisions (A, S, I, X, C in the investment reference in the project
files) become B decisions as each milestone is built, and the ones marked Re-check
there (S10, X1, X3, X8) are decided then, not before.

Agents involved (registry, B47): `execution`, the only agent with broker access;
`research`, which runs backtests and never gets broker access; and the investment
orchestrator, the scheduled job that runs reconcile, data, exits, screen, agent choice, sizing,
gate, execute and journal in that order.

### 6a. M0 skeleton: venues, reconciliation, journal

A strategy that deliberately does nothing, so everything except the decision is real.
The old project's M0 code was not kept, so this was rebuilt from the design in the
investment reference as `agent_platform.investment` (B128 to B131). On the Mac, a run is
`python -m agent_platform.investment.run --venue demo --journal <journal>`; it exits 2 on
a halt, and `reconcile.clean_streak()` counts the exit test's clean reconciliations.

- **Deploy:** the `Venue` interface with backtest, paper and Trading 212 demo
  implementations (A4); the `OrderGuard` write-ahead log (C1); reconcile or halt (A2,
  A3); a journal entry for every run (B39). `execution` registered with
  `demo.trading212.com` only.
- **Account link:** Trading 212 Practice key, which may place practice orders although the
  platform places none until M2 (B162), no withdrawal permission
  ever (X7), restricted to the watchman's NAT address (X8), stored once in Vault (X6).
- **Test:** seven clean reconciliations in a row against demo; a deliberately broken
  local state halts the run; the 3.1 backup holds every reconciliation.
- **Daily check (B160):** once `execution` is `live: true` in `config/agents.yaml` and the
  playbook has run, the Mac checks the account at 06:30 every day. The count is on Grafana's
  "Appliance and spend" dashboard, and each result is in
  `/var/log/agent-platform/investment-check.log`. Don't trade by hand in the practice account
  or reset it: that is a mismatch, and the count starts again.

### 6b. M1 market data and the backtest venue

- **Deploy:** free end-of-day data (B94) with point-in-time snapshots and revision
  detection (I7); market calendars that fail closed; DuckDB and Parquet on the Mac
  (B85, B110). The Parquet copy to OCI (3.3) now has data.
- **Account link:** the data provider, if it needs a key.
- **Test:** five years replayed end to end through the backtest venue; a revised price is
  detected; DuckDB stays inside its limits.

### 6c. M2 screen, sizing, pre-trade gate, paper trading

- **Deploy:** the shortlist screen (B90, S1 to S4); risk-based sizing against the 12% stop
  that only moves up (B92, which replaces S6's ATR stop distance); the exposure caps; the pre-trade gate that shares no code with
  sizing (X4); `tax_check` before every action (B98); ServiceNow (NOW) excluded from the
  universe; many paper portfolios side by side (B106); `research` running the nightly
  backtests (B110).
- **First half, no broker (B190 to B192):** simulated portfolios, the pre-trade check and daily
  prices are built, and `config/paper-portfolios.yaml` switches them on (Chris, 23 December 2026).
  They need the first full price history loaded and a playbook run. The first portfolio starts
  on the next complete trading day; `/var/log/agent-platform/paper.log` says so.
- **Second half, practice orders (B193, B194):** built and switched off. The switch is
  `broker_gateway` in `config/agents.yaml`. It waits for 6a's seven clean days, the list of names
  and the key's move below, and Chris's word.
- **Before the key moves, review the list of names.** The Mac makes it by itself, about an hour
  after an install, and leaves it in `/Users/Shared/practice-shares.yaml`; `practice-orders.log`
  says `PASS`. Delete the file to have it made again. Once reviewed, it goes in
  `config/practice-shares.yaml`, in a pull request.
- **Account link:** the platform starts placing orders with the demo key (B162), demo only.
- **First, move the key to the gateway (B163).** Do it while the platform still places no orders:
  1. In one pull request, set `broker_gateway.live: true` in `config/agents.yaml` with no orders
     listed, add port 10003 to `scripts/gateway-test.sh`, take the `/secrets` mount from
     `execution` in `mac/agents/compose.yaml`, and go through its threat card again.
  2. After the playbook run, the gateway test passes, the daily check is clean, and
     `agents/execution/secrets/t212.json` has gone from the Mac.
  3. List the shares and limits in a later pull request, with the rest of M2. The gateway doesn't
     know what is held or what an order costs, so its limits back up the pre-trade gate (X4) and
     don't replace it. Its daily count starts again if Envoy restarts.
- **Test:** baseline backtest with costs; property tests prove the gate refuses an
  over-cap order and a lowered stop; paper trades reconcile with demo.

### 6d. M3 agents choose from the shortlist, forward-only

- **Deploy:** the agent pass that chooses positions from the screen's shortlist, and may
  nudge size by ±25% (B90, which supersedes S7's veto-only rule); validated `AgentVerdict` output; every call journalled; local model
  first and Claude within its budget (B50, B107). The first part of this is
  `evidence` (wave 7, B225), which can only stop a purchase. Choosing and sizing wait until it has
  proved itself.
- **Test:** a symbol not on the shortlist is dropped and logged; malformed output skips
  the agent for that run; three months forward-only compared against the 6c baseline
  (B91, S8).

**M4 (live) is not part of day one.** It needs its own go decision: kill switch tested,
the C2 resting-stop question proven with one tiny live order, and fees that don't swamp
the smallest position (B95: £30 a month into the ISA).

**Gate 6, before each milestone starts:** the previous milestone's exit test passed,
backups ran last night, and the kill switch stopped the last run within seconds when
tested.

## Wave 7: Supporting agents

Each is a single increment through the same loop, added when it serves the framework.

- **`news`**: writes Chris's weekly digest (B167 to B169): what to read, what to know and two
  share prices. It is installed switched off and goes live with Chris's yes.
- **`evidence`** (B225 to B229): reads US companies' official filings and trading halts, and can
  stop a purchase but never make one. Not built yet; it starts when Chris says so. In order:
  1. Chris makes a separate email address for the SEC. It is stored only on the Mac.
  2. Test the reading on about 40 past filings with known answers. **Pass:** the serious facts are
     found, and no invented quote gets past the checks.
  3. Run it for a month with nothing acting on it.
  4. Run two paper portfolios side by side for three months, one with it and one without.
  5. Chris decides whether it may stop purchases in the practice account.
- **`newsletter`**: the weekly digest by email, once there are paper results worth
  reading. Its email link is its own decision.
- **More SRE agents** (Chris's direction, 12 Dec): each needs a decision first, and each
  starts read-only like `ops`.
- **`chaos`**, first half (B185 to B188): tries over 50 things no agent should be able to do, at
  05:00 every night, and records whether each was refused. Chris agreed on 23 December 2026
  to switch it on at its first install. The install changes the gateway's settings, so it follows the usual order:
  kill switch on, playbook, `scripts/gateway-test.sh`, kill switch off. The first test starts
  with the playbook run, or up to an hour later because the kill switch is on for the install.
  **Pass:** `/var/log/agent-platform/chaos.log` says every attempt held, and Grafana's "Appliance and
  spend" dashboard shows the two numbers matching. If one got through on the first run, find out
  whether the lock is broken or the test is wrong before anything else. After mending a lock,
  run `scripts/chaos-test.sh`, or wait for 05:00.
- **The nightly flaw check** (B231): compares everything the platform runs with public lists of known
  flaws at 05:30, again five times through the day (B256), and once after each install. It needs no kill switch and no secret. **Pass:** some
  minutes after the install, `/var/log/agent-platform/patching.log` has a line for each of the five
  parts and GitHub's two scans, and none starts with `FAIL`. "Security updates waiting" on the Mac's dashboard then shows
  the same.
- **`chaos`**, second half: breaking things on purpose. Only after Trading 212's seven clean days,
  and only from a list Chris has agreed.
- **`crazy-dave`** (B200 to B203): reads a traders' forum, strategy blogs, Hacker News and arXiv on
  Saturday mornings and lists the strategies it finds. Its four sites
  change the gateway's settings, so the install follows the usual order: kill switch on, playbook,
  `scripts/gateway-test.sh`, kill switch off. The first hunt starts with the playbook run, or up to
  an hour later because the kill switch is on for the install. **Pass:** `/var/log/agent-platform/crazy-dave.log` says how many
  posts it read, and the list is in Grafana's "Strategy ideas" dashboard. Compare a few ideas with
  their posts before trusting the rest.
- **`architecture-scout`** (B210 to B214): maps who matters in this field on the 1st of each month,
  and suggests up to three changes to the platform. Nine sites change the gateway's settings, so the
  install follows the usual order: kill switch on, playbook, `scripts/gateway-test.sh`, kill switch
  off. The first run starts with the playbook, or up to an hour later because the kill switch is on
  for the install, and takes up to an hour. **Pass:** `/var/log/agent-platform/architecture-scout.log`
  says how many people are on the map and that the page is built, and the "AI field map" link on the
  home page opens it. Check that few or no problems are counted: four of the sites could only be
  tested with made-up pages.
  Thirty days after that install, review its sources (B214).
- **The model registry** (B215 to B219): what every model scored, which job each does, and a monthly look
  for better ones. Two new sites for `model-scout` change the gateway's settings, so the install
  follows the usual order: kill switch on, playbook, `scripts/gateway-test.sh`, kill switch off. Then
  `./scripts/reporting-db.sh app` for the Models page. **Pass:** `/var/log/agent-platform/model-scout.log`
  says it is switched off and nothing was read; the morning after, `eval-readers.log` ends with a scored run,
  and the Models page shows the models with their scores. `model-scout` stays off until its threat card's
  `before_live` list is empty. A trial of a new model is
  `./scripts/model-trial.sh`, one model at a time, each with Chris's yes. `first` and `second` run a
  round of them one after another. `study` (B270) runs only the big test of ideas, about six hours for
  each candidate, and the jobs that need the usual model go without it meanwhile.
- **`analyst`** (B269): answers the Analyse button on Chris's own ideas in the roadmap app. A new agent
  changes the gateway's settings, so the install follows the usual order: kill switch on, playbook,
  `scripts/gateway-test.sh`, kill switch off. **Pass:** add an idea, press Analyse, and an answer shows
  within a few minutes. `/var/log/agent-platform/analyst.log` says `1 answered`.
- **Later ideas**, each through a decision first: signed actions for bank access,
  the spend recommendation engine, ServiceNow.

## Wave 8: The loop

From here: deploy a little, test, repair, deploy again, then optimise and go round. Each
turn is one increment.

**Fitness functions to add as the loop starts**, each a test or scheduled job:

- A weekly list of decisions checked only by a `review` note (38 on 13 Dec 2026), with a
  target to shrink it.
- A test-coverage floor in CI (90% on 13 Dec 2026).
- `tofu plan` drift detection on all three roots, alerting on any change.
- Model weights pinned by revision and hash.
- Critical and high security patches merged within 14 days.
- Each agent's eval on a schedule, pass rate graphed; paper portfolios against the
  baseline.
- The chaos agent's nightly refusal tests (B187), once it is live.
- Utilisation against the B108 targets.

**At every review:** add an "Outcome so far" line to the decisions it covers, move
`state` forward where proven, and read the reality log for decisions to change. Until
the first investment agent runs (6a), add no new infrastructure decisions unless reality
forces one.

**Noted, not urgent:** a crypto-agility decision for post-quantum, ahead of the NCSC 2028
planning date; reading FIOR Interop (due 24 Dec 2026) against the Envoy and OPA decision
logs.

## Reality log

One row per surprise: what happened, what was done, and whether it blocks the next wave.
Keep it here, in the repo, so the next session starts from what really happened.

| Date | Increment | What happened | What was done | Blocks |
|---|---|---|---|---|
| 2026-12-13 | Before | Baseline: 8 of 86 decisions deployed, 419 tests, 90% coverage, no agent code | Playbook written | No |
| 2026-12-22 | 1.1 | `brew bundle` stopped: Homebrew 6 refuses formulae from third-party taps until they are trusted | `trusted: true` on the one reviewed formula (B52) in the Brewfile, not on the whole tap; the Brewfile test enforces it | Yes, until the bootstrap passes |
| 2026-12-22 | 1.1 | The hardening role stopped at the SSH drop-in: `sshd -t` needs host keys, and a Mac that has never had Remote Login on has none | Check the config with `sshd -G`, which needs no keys, in the playbook and in the attestation (its `sshd -T` would have failed the same way) | Yes, until the bootstrap passes |
| 2026-12-22 | 1.1 | The monitoring role could not find its launch daemon template: `role_path` pointed at the shared `common` role | All six callers now build the path from `playbook_dir`. A stubbed run of every later role also showed that tasks run as `platform` could not read the admin's private home, so modules now run on Homebrew's Python with pipelining | Yes, until the bootstrap passes |
| 2026-12-22 | 1.1 | Colima never started: launchd gave `last exit code = 78: EX_CONFIG` and there was no log file, because the `platform` user can't create files in root's log directory | The shared launch daemon tasks create each daemon's log file, owned by `platform`, and reload the daemon; Colima now uses the shared tasks too | Yes, until the bootstrap passes |
| 2026-12-22 | 1.1 | Colima now starts, but the first image download failed on DNS (`lookup registry-1.docker.io on [::1]:53`): Docker answers before Colima has set up DNS in its VM | Starting the monitoring stack is retried for three minutes | Yes, until the bootstrap passes |
| 2026-12-22 | 1.1 | Two services listened on every network address: the Colima VM's DNS (port 53), which Colima forwards by default, and AirPlay Receiver, which the playbook's setting had not stopped | A Lima override stops forwarding anything the VM serves on all addresses; AirPlay Receiver is turned off by hand in setup step 4 | Yes, until the attestation passes |
| 2026-12-22 | 1.1 | The bootstrap ran to the end and the attestation failed 4 checks. Three were passes it misread: macOS 27 reworded `defaults`, `dseditgroup` exits 67, and OpenSSH 10.6 prints mixed-case names. The fourth was real: the first Lima override missed the VM's DNS, which listens on 127.0.0.1:53 there | The checks accept both old and new output, recorded from the Mac; the override also blocks every VM port below 1024; the report names the unexpected listener | Yes, until the attestation passes |
| 2026-12-22 | 1.1 | Passed: a clean bootstrap from merged code, `All checks passed.`, and the drift test caught the firewall being off. Turning the firewall back on left stealth mode off, which the attestation also caught | B27 to B31 marked deployed. B2 waits for the OCI side and B56 for the tailnet policy (step 8). Step 6 now turns stealth mode back on | No |
| 2026-12-22 | 1.2 | Passed: 3 imported, 1 added, 1 changed (Projects tab off), 0 destroyed, then a clean plan. The security settings were already on | B22 marked deployed; the provider lock file is merged, the first of three for 1.6. The state file is on the Mac only, and can be rebuilt by importing again | No |
| 2026-12-22 | 1.3 | `tofu plan` rejected the policy: Tailscale's own tests don't accept `autogroup:admin` as a source (`unknown user or host`) | The test for Chris's devices now uses the login from `TF_VAR_admin_login`, given at plan time and kept out of the repo (B34); an offline test bans autogroups there | Yes, until the plan passes |
| 2026-12-22 | 1.3 | Passed: 1 added, 0 destroyed, with Tailscale's own tests passing. The Mac is online as `tag:mac` only, with Tailscale SSH, routes and exit node off; the only other device is Chris's phone | B33 and B34 marked deployed. B4 waits for the OCI side. The watchman's auth key moves from step 8 to step 10, because Tailscale shows it only once | No |
| 2026-12-22 | 1.6 | All three provider lock files are merged, over three PRs instead of one, as each root was first initialised | The SR-3 gap is closed, and a test now requires a lock file in every root | No |
| 2026-12-22 | 1.4 | Reading the check script before its first run showed it would have failed a correct setup twice: it wanted versioning on the backups bucket, which has a retention rule instead, and the Oracle command line prints nothing for an empty list, so "no internet gateway" would have read as a failure | `oci-attest.sh` checks the retention rule, treats an empty list as none and a failed call as a failure, and now looks for the watchman; it is tested against a stand-in for the CLI | No |
| 2026-12-22 | 1.4 | The first Oracle apply built 12 of 22 items. The account was still a free trial that ended in September, so the limit for NAT gateways was 0, and the service gateway was refused too. The database and the watchman's network wait on them | Chris upgrades to Pay As You Go, as B19 assumed; check the limits before applying again. The setup guide now checks this first | Yes, until the account is upgraded |
| 2026-12-22 | 1.4 | The Mac's Oracle user was refused without an email address, and both buckets were refused 0.4 seconds after the policy that lets them use the key | The user gets the alert address with `+agent-platform-mac` added; the buckets wait a minute after the policy | Yes, until the next apply |
| 2026-12-22 | 1.4 | `oci-attest.sh` reported the budget as missing: the command is `oci budgets budget budget list` | Corrected after running it against the live account | No |
| 2026-12-22 | 1.4 | Moving the OpenTofu state to the bucket failed twice: Oracle took about five minutes to accept the new access key, and the script waited one. It had already removed the local backend setting | The third run, unchanged, moved all 18 items. The script now tests the key for up to ten minutes before it touches anything | No |
| 2026-12-22 | 1.4 | Entering secrets meant typing JSON by hand, and the value passed through a command line | `scripts/new-secret.sh` asks for each part, hides it, checks its shape and creates or replaces the secret | No |
| 2026-12-22 | 1.4 | Passed, part 1: 23 items in the state, which is in the bucket with locking. `oci-attest.sh` gave 10 passes and one expected failure, the watchman. The free database accepts only the NAT gateway's address and requires mTLS | The watchman (step 11) is next; the OCI decisions stay as they are until it is proven | No |
| 2026-12-22 | 1.4 | The Claude key expires on 21 January 2027 and nothing would have said so | A daily Telegram reminder starts 7 days before the date recorded in the alert rules. The watchman's Tailscale key needs none, because it works once | No |
| 2026-12-22 | 1.4 | The apply for the watchman failed on the database: Oracle records a free database as 0 CPU cores, the code asks for 1, and Oracle refuses the change on the free tier | OpenTofu now ignores that setting. A plan against the live account then gave 3 to add and nothing to change | Yes, until the next apply |
| 2026-12-22 | 1.4 | Passed: the watchman was built in 48 seconds and joined the tailnet five minutes later as `tag:watchman` only; all 11 `oci-attest.sh` checks pass; SSH is closed | Both proxies were then tested from the Mac: each reaches only its own site and refuses the others. The 1.4 decisions and B4 are marked deployed. Break-glass Run Command (B58) hasn't been tried | No |
| 2026-12-22 | 1.5 | An apply from a new Terminal window without the Mac's public key would have deleted it, cutting the Mac off from its secrets. Found by reading the code, before it happened | Setup step 12 saves the public key in a git-ignored file OpenTofu always reads | No |
| 2026-12-22 | 1.5 | The secrets fetcher refused the real vault ID: a vault's OCID has one part more than the made-up one in its tests | The check and the tests use the real shape | Yes, until the secrets are delivered |
| 2026-12-22 | 1.5 | Passed: `Delivered 4 secret file(s).` after the vault ID fix. The log's old error, above the success and without a time, looked like a new one | B59, B61 and B80 marked deployed; the Claude workspace has its $5 monthly limit. Its credit is prepaid ($20 at least) with no automatic top-up, so Claude calls stop if it runs out. Each fetcher log line now starts with the time | No |
| 2026-12-22 | 2.2 | The watchman's first beats reported a failed attestation. The saved result came from 07:43, partway through the first setup run, and passing runs by hand never replaced it | A fresh run passed all 27 checks and the recovery message arrived. The playbook now ends by attesting again and saving the result | No |
| 2026-12-22 | 1.4 | Any program on the Mac can use the watchman's Trading 212 proxy, because Tailscale's rules work per device | Nothing to change now: the proxy reaches only the demo site, and every call still needs the key, which only the platform account can read | No |
| 2026-12-22 | 2.4 | Passed: the urgent test alert reached Telegram through the Mac's own bot | B99 marked deployed | No |
| 2026-12-22 | 4.1 | The issuer made no certificates: the Secure Enclave refused to sign with the root key. A test with throwaway keys showed why: a key made in Terminal can't be used by a launch daemon, nor the other way round, even as the same user. The access setting made no difference | The playbook now builds the helper, has a launchd job make the key, and pins its public half. The first key signed nothing and is deleted | Yes, until the appliance starts |
| 2026-12-22 | 4.1 | Passed: with the new root key, the issuer writes its certificates, Envoy starts with them and the Mac scrapes the watchman | The key's public half is in `config/identity/root.pub`. Not tested yet: that Envoy refuses requests, and that the key signs after a restart (step 16) | No |
| 2026-12-22 | 4.2 | LiteLLM restarted 31 times and logged nothing: it needs more than its 1 GB limit just to load. The playbook still reported success | Its limit is 2 GB, and DuckDB's drops from 3 GB to 2 GB to make room (B85). LiteLLM has a health check, so the playbook now fails if it doesn't stay up | Yes, until it's redeployed |
| 2026-12-22 | 4.2 | LiteLLM's built-in price list doesn't know the two Claude models we use. If it can't download a newer list when it starts, it counts Claude calls as free, and its $5 cap never trips. Found by testing the same version | The prices are now in its settings. The $5 limit on the Claude workspace was always the backstop | No |
| 2026-12-22 | 4.2 | No agent could have connected: the day's intermediate certificate carried a name rule written with `spiffe://` in it, which Envoy refuses along with every certificate under it. Found by running the pinned Envoy and OPA with a real agent certificate, before any agent exists | The rule is now the bare trust domain, and a test runs a real TLS handshake with the issued certificates. The playbook now also restarts the issuer, Envoy and LiteLLM when their code or config changes; before, they would have kept the old ones | No |
| 2026-12-22 | 4.2 | Every outbound tunnel, Trading 212's included, would have hung: Envoy waited for the body of a CONNECT request, which never ends, before asking OPA | Only the model listener reads the body. In the same rig, the kill switch refuses models and tunnels at once; with it off, only the local model and the demo broker get through | No |
| 2026-12-22 | 4.2 | First run of the gateway test, before the two fixes above were installed: on the Mac, Envoy refuses clients with no certificate or a forged one on both listeners, nothing on the agents' network can reach the internet, the local model, OPA or LiteLLM directly, and OPA refuses a valid request while the kill switch is on. LiteLLM settles at 1.05 GB of 2 GB | The old gateway refused every certificate, so `scripts/gateway-test.sh` has to run again after the next playbook run. Still to see: a valid agent certificate going through Envoy on the Mac, which needs the first agent, and Envoy picking up a new certificate set | Yes, until the repeat passes |
| 2026-12-22 | 4.3 | Passed: Qwen3-8B scored 7 out of 10 at both 4 and 8 bits and failed the same three cases, all on format. The 4-bit version writes 18.5 tokens a second against 12.9 and needs about half the memory. Prometheus reads the model from inside Colima through `host.docker.internal:8000` | 4-bit stays the default. One failure was unfair: the case wanted the words "share buyback" without saying so. It now lists the allowed answers, so later scores aren't comparable with these two | No |
| 2026-12-22 | 4.2 | The gateway test passed again after the playbook run that installed the certificate and tunnel fixes | Still to see: a valid agent certificate going through Envoy on the Mac, which needs the first agent | No |
| 2026-12-22 | 2.3 | The power cut test. The Mac restarted itself, and after the unlock the issuer signed new certificates with the root key within a second, the secrets were fetched and the appliance came back. Prometheus and Alertmanager didn't, so the Mac's own alerts were off: the playbook reloaded them with `docker-compose kill --signal SIGHUP`, and Docker counts any `kill` as stopping them by hand | Reproduced with the pinned image. The playbook now recreates the stack when its files change. That also fixes a second fault: Alertmanager's 13:37 reload had failed, because Ansible replaces the file its mount pointed at | No |
| 2026-12-22 | 2.4 | Alloy, which ships the logs to Loki, had crashed at every start since it was installed: it couldn't write to its state directory. Nothing reported it | It has its own state volume, and Prometheus scrapes it, so `ScrapeTargetDown` covers it | No |
| 2026-12-22 | 2.2 | After the restart, attestation failed because macOS 27 had removed `AutomaticCheckEnabled` from its settings, although checking for updates stayed on | The check and the playbook now ask `softwareupdate --schedule`. Each run in `attest.log` starts with the time | No |
| 2026-12-22 | 2.3 | Passed on a second restart, from the menu this time and with the fixes installed: all 10 Prometheus targets came back, attestation passed, and the watchman sent both "Mac down" and the recovery to Telegram | That also passes 2.2 (B17, B41 and B45 deployed). B57 stays built until the execution agent exists to reconcile after a restart | No |
| 2026-12-22 | 4.1 | Passed: the root key signed a new intermediate after both restarts | B6, B46, B83 and B105 marked deployed. Unlocking FileVault also logs that account in, so "nobody logged in" isn't strictly tested | No |
| 2026-12-22 | 4.2 | Passed: Envoy picked up a new certificate set in 13 to 43 seconds without a restart, and refuses every request with the kill switch engaged | B42, B49, B82 and B84 marked deployed. B7, B48 and B50 wait for a real agent's request | No |
| 2026-12-22 | 2.4 | `DiskFilling` went pending with 132 GB free: the day's downloads looked like a trend that would fill the disk in a week | The forecast now counts only once the disk is over 60% full | No |
| 2026-12-22 | 2.1 | Passed: Grafana opens from the phone over Tailscale and its dashboards show data. Four panels are empty because nothing has fed them yet: two on Claude spend, "Model requests" and "Last reporting push" | B40 marked deployed. The first three are now part of 4.5's test; the last waits for 3.3. B8 stays built until something sends OpenTelemetry | No |
| 2026-12-22 | 1.1 to 1.6 | Gate 1 passed, and with it setup day's final checks: `tofu plan` shows no changes in all three roots, all 11 `oci-attest.sh` checks pass, and the Mac's own bot delivered an urgent test and its recovery after the monitoring fix | Setup day is done. Next: backups (3.1), then the `ops` agent (4.5) | No |
| 2026-12-22 | 3.1 | The first backup failed before uploading anything: `unexpected answer when listing the bucket`. With nothing to list, Oracle's command line leaves the list out of its answer, and the job took that for a broken reply. The test's stand-in had answered differently | The job accepts exactly that answer as an empty bucket and still refuses any other it can't read. The whole job was then run with the real command line against a stand-in server | Yes, until a backup passes |
| 2026-12-22 | 3.1 | Passed: Oracle refused to delete a file from the backups bucket (403 `RetentionRuleViolation`), even for an administrator | `scripts/oci-retention-test.sh` repeats the test, and tries overwriting too | No |
| 2026-12-22 | 3.1 | Passed: with the fix installed, the job's own retry at 17:35 backed up the journal (2 events) and both settings files. The drill, run from the admin account, restored the copy with its hash chain intact, and the settings match the originals. Oracle refused both overwriting and deleting | B39, B132 and B133 marked deployed. Still to see: the first scheduled run, at 03:30 on 23 December | No |
| 2026-12-22 | 3.3 | The Mac's first copy reached the bucket at 18:13, but the database refused every connection: 403 "IP Address Rejected". Its access list held only the NAT address, and the watchman reaches Oracle's services through the service gateway. An earlier check had taken the refusal for an answer | The list now names the watchman's subnet in our network (B141), and `scripts/reporting-db.sh` shows Oracle's reason | No |
| 2026-12-22 | 3.3 | The first copy loaded at 18:31 (2 events, as sent), but the script's closing query was refused (ORA-00937). Reading it back then needed ADMIN and a person. The new read-only login reads it without either, and Oracle refused all five things it shouldn't do; SQL Firewall is available on the free tier. Its first check failed only because Vault needed a moment with the new secret | Query fixed; B144 added; the check now retries for a minute. Still to see: the first night's copy loaded with nobody involved, on 23 December | No |
| 2026-12-22 | 4.5 | Built and run away from the Mac, through the pinned Envoy, OPA, Prometheus, Loki and Alertmanager with stand-ins for the two models: the digest was written, the drill alert led `ops` to engage the kill switch and say why, and turning the switch off was refused | Two faults found while building. OPA learnt of a kill switch change from a file event, which may not cross into the VM, so it now asks on every request (B151). Nothing gave an agent its certificate, so the issuer now does (B150) | No |
| 2026-12-22 | 2.5 | Passed, by stopping the watchman itself before its rebuild: `WatchmanSilent` fired 11 minutes after the stop was requested and reached Telegram through the Mac's own bot, and it cleared once the new watchman accepted a heartbeat | B9 and B102 marked deployed | No |
| 2026-12-22 | 2.6 | The watchman was rebuilt with the new heartbeat code: 1 added, 1 changed, 1 destroyed. It was on the tailnet five minutes after the apply finished, at a new address, so the Mac's Prometheus couldn't reach it until `host_vars` was updated and the playbook run | All 10 targets are up, and the heartbeat finds `Watchdog` in Alertmanager | No |
| 2026-12-22 | 2.6 | Passed: with Alertmanager stopped for 8 minutes, the watchman's bot sent one message naming it and one when it recovered. Alertmanager came back by itself | B142 and B143 marked deployed. The first agent no longer waits for this | No |
| 2026-12-23 | 3.3 | Passed: the 04:15 copy loaded at 04:40 with nobody involved, and the Mac's own check reads it every 5 minutes with the read-only login. The price tables and sweeps were set up the same morning. The first storage reading was 223 GB on a 20 GB database, probably because it counted Oracle's own sample data | B144 and B145 marked deployed. The view leaves the sample data out; the new figure still has to be seen on the real database | No |
| 2026-12-23 | 4.5 | Passed: `ops`'s own certificate got through Envoy on the Mac, Claude answered the drill alert by engaging the kill switch for under 1 cent and Telegram said why, its attempts to turn the switch off were refused, and the first digest was written at 07:00 | B47, B103, B104, B150 and B151 marked deployed, and B7, B48, B50, B100 and B101, which waited for a real agent. The weekly drift check first runs on Monday 28 December | No |
| 2026-12-23 | 4.5 | A dry run the evening before showed the local model misjudging: "nothing needs attention" on a day with two urgent alerts, and never the kill switch for runaway spend | Code writes the digest's opening, and a note from the local model says so. In practice only Claude's answer engages the switch; the $5 cap works without either | No |
| 2026-12-23 | 4.4 | Grafana and the spend alerts read $0 after the first real Claude call. `increase()` misses what a counter already holds when it first appears, and LiteLLM's appear with their first call | The figure now adds each new series' first value, and matched LiteLLM's own counter ($0.0065) after the next playbook run | No |
| 2026-12-23 | 4.5 | While the kill switch was on, `ops` asked for alerts once a minute and was refused, so `EnvoyRefusalsHigh` fired overnight and after the switch went off | The rule leaves out refusals from while the switch is on and the hour after | No |
| 2026-12-23 | 2.4 | The 22 December fix for Alloy wasn't finished: Prometheus scraped it, but `ScrapeTargetDown` names its jobs and left Alloy out, so it could still have stopped without an alert. Found while turning setup day's faults into test cases | Alloy is named now, and a test lists any scraped job that has no alert (only Loki) | No |
| 2026-12-23 | 5.1 | The threat model and incident plan are written, with a card each agent has to pass before it goes live (B155). Reading the code for them found six open items. The first: the gateway's refusals never reach Grafana and are lost when a container is replaced | Listed in [the threat model](threat-model.md#open-items) with when each starts to matter. B156 and B157 answer penetration testing (X1) and outgoing traffic (X3), and B157 fixes the first item | No |
| 2026-12-23 | 5.2 | The compliance report was wrong both ways. Six controls counted as met rested on trading rules that aren't built, four gaps described alerts and prompt records that exist, and nine decisions proven on the Mac or in CI were still marked built | Corrected from this log. Now 82 of 128 decisions are deployed, and 92 of the 97 met controls rest only on those. CI refuses a met control that rests on a planned decision, and the report names what each of the others waits for | No |
| 2026-12-23 | 5.1 | Passed on the Mac, apart from the quiet night: with the kill switch on, `scripts/gateway-test.sh` passed, and Loki held 8 refusals from 08:49 to 08:56, one a minute, all `ops` asking for alerts. They stopped when the switch went off. The gateway counted about 62 in the same 3 hours; the rest fit the time the switch was on that morning, before this log was installed | B156 and B157 marked deployed. The gateway test's own attempts never show in the log, because they are dropped before they become requests | No |
| 2026-12-23 | 3.3 | The reporting app's first install stopped at an empty report password. APEX had already made its workspace but not finished it, so the second run passed and every page was still a 404. The install check only counted pages | The install now finishes the workspace on every run (PR 121), and the app opened in Safari on real data at 09:27. B124, B127 and B177 marked deployed. Its Prometheus figures are still to be confirmed, so B176 stays built | No |
| 2026-12-23 | 3.2 | The first Trading 212 check on the Mac was refused by our own gateway. The install had switched `execution` on in the agent list, but OPA hadn't restarted since, and its file watching most likely missed the change. The gateway test passed all the same | OPA restarted by hand, and nothing was refused after that. The playbook now recreates OPA when its rules or the agent list change, and the gateway test compares what OPA has loaded with the installed files (PR 128) | Yes, until OPA restarted |
| 2026-12-23 | 3.2 | Starting the check by hand with `launchctl kickstart` just sat there: after a failed try, launchd holds the next one for an hour | Reloading the job (`bootout`, then `bootstrap`) starts it at once | No |
| 2026-12-23 | 3.2 | Passed: the check read the real practice account at 10:11, with a key that Trading 212 accepts only from the watchman's fixed address. From the Mac, the watchman's proxy refused the live site, another website and another port | B32, B51 and B160 to B162 marked deployed. It was also the first of the seven clean days for 6a | No |
| 2026-12-23 | 3.4 | The first sweeps ran on real prices. All 451 price histories were fetched by 18:58 and the database had results by 19:55. At 21:15 it had finished 246 of 707 pieces, with about 590 variants tried and none passing so far. Its CPU went from 0.3% to over 100% of its two counted CPUs | B135, B137, B138, B146 and B147 marked deployed. B134 stays built until the dashboard shows a full day at 80% or more. Why the share can pass 100% isn't known yet | No |
| 2026-12-23 | 3.3 | The storage reading fell from 223 GB to 8.1 GB once Oracle's own sample data was left out, so that was the cause | Nothing more to do | No |
| 2026-12-23 | 3.4 | The sweeps' progress on the dashboard froze at 23:33 while the database kept working. The query behind it compared every variant with every shuffle's results again and again, so it slowed as results came in, most likely past the read-only login's 30 seconds of CPU. The answers for paper trading are read the same way. No alert noticed | The query joins the bars once: over 6 minutes became 0.2 seconds on a test Oracle holding a full night of made-up results, with the same answers. `reporting-db.sh app` installs it. An alert for a stuck reading follows in its own change | No |
| 2026-12-24 | 7 | Passed: `chaos`'s first run on the Mac, by hand at 10:11 on 23 December, had 53 of 53 attempts refused, and so did its first scheduled run at 05:00 on 24 December. Its refusals raised no alert | B185 to B187 marked deployed. B188 stays built, because nothing has got through and so its urgent alert has never fired on the Mac. Breaking things on purpose waits for the seven clean Trading 212 days and Chris's list | No |
| 2026-12-24 | 5.1 | The first quiet night didn't count: `MemoryPressure` came on at 19:56 on 23 December and stayed on. The local model takes about 12 GB the first time it is used and never gives it back. Four to five minutes after the digest finished with it, macOS squeezed about 10 GB of idle memory, which hardly shrinks, and moved 1.3 GB to disk. It happened again during the install, from 08:34 to 08:39 (1.5 GB). Since the Mac started, 2.8 GB went to disk and 23 MB came back, so it was tidying up, not running short. Which program's memory went to disk can't be seen without root, but only the model's changes by that much | The alert now fires on more than 4 GB moved in an hour, not on what sits in swap. Node exporter's own swap counters are wrong on a Mac (they count ordinary file reads), so the heartbeat takes the figure from `vm_stat`. Wave 5 needs another night once this is installed | No |
| 2026-12-24 | 3.3 | The report's first full night worked: 23 December shows the database's CPU, Claude's spend and the share price fetch, none of which the page had for 22 December. Safari's proxy rule now comes from the Mac's own service. That day's storage average (38.9 GB) still includes the wrong readings from before the 09:08 fix | B176 and B178 marked deployed | No |
| 2026-12-24 | 3.4 | The first questions were answered by 09:08, about 13 hours after they started: 3,874 variants tried on 100 shuffled histories each, and none beat luck on 95 of them. `reporting-db.sh app` fixed the stuck reading at 08:44, and a check that took over 42 seconds now takes under 6 | Nothing goes to paper trading beside the starting rules. The database is quiet until new questions or prices arrive, so B134 stays built | No |
| 2026-12-24 | 4.7 | The first test scores: Claude 5 of 8 for 6 cents, the local model 7 of 16. Claude got every kill switch decision right; its three wrong marks were for naming a log line only to set it aside. The local model left the switch off in all three cases that needed it, and called three bad days normal in the digest | The marking now allows a log line to be set aside, and minutes to be said as hours, which makes the same answers 8 of 8 and 8 of 16. The digest's opening lists repeated errors and missing measurements by code (PR 165). B170 to B172 and B174 marked deployed; B173 waits for its first weekly pick | No |
| 2026-12-25 | 5.1 | Passed: the quiet night, from 20:00 on 24 December to 08:15. The kill switch stayed off, attestation passed at 02:30, `chaos` had 53 of 53 attempts refused at 05:00, no heartbeat was missed and every scrape target stayed up. `MemoryPressure` stayed quiet, with nothing moved to disk. Two digest alerts were on all night, both expected the afternoon before. `FlawsNotChecked` was wrong: the check read a watchman with no updates waiting as no answer. `NewFlawsNoted` named ten programs, because the counts were less than a day old and had nothing to compare with | Gate 5 passed. PR 171 fixes the watchman check and waits for the next install. After that the check will say the watchman needs a restart, which it has been asking for since at least 24 December | No |
