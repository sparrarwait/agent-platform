# Day one readiness playbook

The order of work from an empty Mac to the first agent running, and the loop after it.
[Setup day](mac-setup.md) is the copy-and-paste detail for phases 1 to 4; this playbook
says what each phase is for, what must be true before the next one starts, and what to
do when reality disagrees with the plan. It will.

"Day one" is a sequence, not a calendar day. Phases 1 to 3 fit in one long session if
nothing breaks; the rest take as long as they take. Stop at any gate that is red.

## How to use it

- **Gates are go/no-go.** Each phase ends with a short list of checks. All green: go on.
  Any red: fix it, or write down why it is safe to carry, in the [reality log](#reality-log).
  Never start agents (phase 6) with a red gate behind you.
- **Progress is decisions marked `deployed`.** When a decision is proven on the live
  system, change its `state` to `deployed` in
  [enforcement.yaml](decisions/enforcement.yaml) and regenerate the compliance report.
  On 13 Dec 2026 that count was 8 of 86. Each phase below names the decisions it should
  move.
- **Reality wins, through the log.** When a step fails or the plan turns out wrong,
  record it in the reality log first, fix it second, and turn anything that changes the
  design into a decision afterwards. Until one agent runs, add no new decisions unless
  reality forces one.
- **The kill switch is step one of every incident.** `killswitch on`, then look.

## Before the day

These cost nothing to do early and remove the most likely surprises.

- [ ] **Expect the first Ansible run to fail.** CI runs on Linux, so the Mac playbook has
      only been syntax-checked. Budget an extra hour for phase 1, and run the `--check
      --diff` dry run from [setup day step 5](mac-setup.md#5-run-the-bootstrap) before
      the real one.
- [ ] **Telegram bot ready.** Create the watchman's bot and note its token and your chat
      ID in Bitwarden. Phase 2 cannot pass without it.
- [ ] **Accounts open:** Tailscale, OCI (Always Free, UK South), Trading 212 Practice
      account, an Anthropic workspace with a $5 limit (B50), Bitwarden CLI logged in.
- [ ] **OCI signing gap accepted on paper.** OCI API keys must be RSA and the Secure
      Enclave only holds P-256, so the Mac's Vault key is an RSA-3072 software key on the
      FileVault disk (B59, B61). That is the deliberate fallback. Phase 5's threat model
      must name it, with what limits the damage: one IAM user that can read two secrets
      and nothing else.
- [ ] **Threat model and incident plan drafted** (finished in phase 5, but start them
      now; see [phase 5](#phase-5-analysis-and-security-check)).

## Phase 1: Pure infrastructure

Setup day [steps 1 to 12](mac-setup.md): Mac hardening, GitHub settings, Tailscale, OCI
part 1, secrets, OCI part 2 (the watchman), and the Mac connected to Vault. The order in
setup day matters (Tailscale and Vault before the watchman); keep it.

Commit the OpenTofu provider lock files as you go, on one branch and one pull request,
for all three roots: `infra/github`, `infra/tailscale` and `infra/oci`. In each, after
`tofu init`:

```sh
tofu providers lock -platform=darwin_arm64 -platform=linux_amd64
```

That closes the SR-3 gap in the [compliance report](compliance/REPORT.md).

**Gate 1**

- [ ] `sudo jq '.passed' /var/log/agent-platform/attest-latest.json` prints `true`.
- [ ] The drift test in [step 6](mac-setup.md#6-prove-the-attestation-catches-drift)
      fails and then recovers.
- [ ] `./scripts/oci-attest.sh` prints `All checks passed.`
- [ ] `tailscale status` shows the Mac and the watchman, and nothing else is tagged.
- [ ] `secrets.log` says `Delivered 2 secret file(s).`
- [ ] `tofu plan` shows no changes in all three roots, and the three lock files are in a
      pull request.
- [ ] Every Ansible failure is in the reality log, with its fix merged or on a branch.

**Mark deployed when proven:** B22 (GitHub settings), the Mac hardening decisions the
attestation covers, Tailscale (B4 for the tailnet half), the OCI base and Vault (B5, B59,
B61).

## Phase 2: Monitoring in place

Nothing runs unwatched. The minimum for day one is the **urgent path to Telegram**: if
the Mac dies, the watchman says so on your phone.

1. Setup day [step 13](mac-setup.md#13-monitoring-over-tailscale): Grafana over the
   tailnet, heartbeat dry run.
2. Send the heartbeat for real and confirm the watchman's receiver sees it.
3. Setup day [step 16](mac-setup.md#16-test-a-power-cut): the power cut test, which is
   also the first live test of the dead-man's switch (B45, B57).

Built later in the loop, not needed to pass this gate: Alertmanager and the two alert
tiers (B99), dashboards as code (B100), scraping the appliance and model (B101), and the
Mac watching OCI (B102). Until B102 exists, a dead watchman is silent: check
`tailscale status` daily by hand and note it in the reality log.

**Gate 2**

- [ ] Telegram received "Mac down" and the recovery message during the power cut test.
- [ ] Grafana opens from your phone over Tailscale.
- [ ] Prometheus, Loki and node metrics are up (`docker ps` in Colima shows them healthy).
- [ ] You know how you would find out that the watchman itself is down.

**Mark deployed when proven:** B45, B57, and the Mac monitoring stack.

## Phase 3: OCI capabilities stood up

The watchman exists after phase 1; this phase makes the rest of OCI useful.

1. **Backups before data matters (increment 9).** Nothing copies the journal off the Mac
   yet. Build the nightly copy to `platform-backups` and a restore that checks the
   journal's hash chain, then run the restore drill once: restore last night's copy to a
   scratch path and verify it. Until this passes, the journal holds nothing you cannot
   recreate.
2. **Broker route.** Confirm Envoy's tunnel to the watchman works and that outbound
   traffic leaves from the watchman's address (needed for the Trading 212 IP allowlist in
   phase 7).
3. **State bucket.** Confirm OpenTofu state for `infra/oci` is in the bucket, versioned,
   and that `tofu plan` from the Mac reads it.

Buckets for snapshots and the reporting feed (B112) wait until the loop.

**Gate 3**

- [ ] A nightly journal copy landed in `platform-backups`.
- [ ] The restore drill restored it and the hash chain verified.
- [ ] The watchman's NAT address is the address the broker will see.
- [ ] `oci-attest.sh` still passes and the budget tripwire is set.

## Phase 4: SRE agents running

Only one SRE agent is agreed: `ops` (B103, B104). It is read-only and its one write is
**engaging** the kill switch, never releasing it. Any other SRE agent needs its own
decision first.

1. Setup day [step 14](mac-setup.md#14-create-the-root-of-trust-and-start-the-appliance):
   root of trust, issuer, and the appliance, with the kill switch **engaged**.
2. Setup day [step 15](mac-setup.md#15-compare-the-4-bit-and-8-bit-local-models): local
   model comparison; commit the winner as the default.
3. Build `ops` (B103): daily health digest from Prometheus, Loki and the journal; engages
   the kill switch on a named alert, and says so on Telegram (B104).

**Gate 4**

- [ ] `issuer.log` shows certificates issued, and Envoy picks up a new set within a minute.
- [ ] The Secure Enclave answers the issuer with nobody logged in.
- [ ] The local model answers from inside Colima via `host.docker.internal:8000`, and the
      4-bit versus 8-bit report is pasted and the winner merged.
- [ ] `ops` posts a digest, and a test alert makes it engage the kill switch and say why.
- [ ] `ops` cannot disengage the kill switch (try it; it must be refused).

**Mark deployed when proven:** B6, B46, B83, B84, B105, the model decisions (B52 to B55),
B103, B104.

## Phase 5: Analysis and security check

A pause to check that what is running is what was designed, before anything acts on
your behalf.

1. Run the nightly attestation and the heartbeat live for at least one night.
2. Update `state` in enforcement.yaml for everything proven so far, then run
   `uv run python -m agent_platform.compliance` so the report's "deployed" column is true.
3. **Agent threat model** (`docs/threat-model.md`): walk the OWASP top 10 for agentic
   applications against this platform, check it against Fior's capability list, and name
   the accepted risks, starting with the RSA software key (B59).
4. **Incident plan** (`docs/incident-plan.md`), one page, kill switch as step one, for
   three cases: a compromised agent, a stolen Mac, and a rogue order.
5. Read the reality log so far. Anything that changed the design becomes a decision now.

**Gate 5**

- [ ] Attestation and heartbeat have run unattended overnight with no alert you can't
      explain.
- [ ] The compliance report regenerated, and the deployed count recorded in the reality
      log.
- [ ] Threat model and incident plan merged.
- [ ] No open item in the reality log is marked "blocks agents".

## Phase 6: Deploy the first agent

**One thin agent, end to end: `news`.** No other agent starts until this one has run
cleanly for a week.

1. Give `news` its egress hostnames in [config/agents.yaml](../config/agents.yaml)
   through a pull request (B47). Keep its Claude budget at $0: it uses the local model.
2. Build it to the thinnest version that touches every layer: certificate from the
   issuer, traffic through the appliance (Envoy, OPA, LiteLLM), the local model, a digest
   written to the journal.
3. Write one eval for it. That eval is the first agent fitness function.
4. Turn the kill switch off for the first run, and watch it.

**Gate 6**

- [ ] `news` got a certificate and every request went through the appliance (check
      Envoy's log).
- [ ] A request to a host not in its egress list was refused.
- [ ] A digest is in the journal, and the journal is in last night's backup.
- [ ] Its eval runs in CI or on a schedule and passes.
- [ ] `killswitch on` stopped it within seconds.

## Phase 7: Security and third-party account links

Links to outside accounts come last, one at a time, each with the narrowest permission
the provider offers.

- **Trading 212:** demo (Practice) only until the live tier (B95). The API key has no
  withdrawal permission and is restricted to the watchman's outbound address. Only
  `execution` may reach it, and `execution` does not run until `news` has had its week.
- **Anything else** (email, newsletters, data providers): one decision per link, saying
  what the key can do, where it lives (Vault only), and how it is revoked.
- Signed actions for orders (the Fior idea) only arrive through a decision.

**Gate 7, for each link**

- [ ] The key is in Vault and nowhere else; the agent never sees it raw.
- [ ] The permission is the narrowest offered, and revoking it is written in the incident
      plan.
- [ ] A request from the wrong agent or the wrong address is refused.

## Phase 8: The loop

From here: deploy a little, learn, check, optimise, and go round again. Each turn of the
loop is small: one capability, one decision, one gate.

**Fitness functions to add as the loop starts**, each a test or scheduled job:

- A weekly list of the decisions checked only by a `review` note (38 on 13 Dec 2026),
  and a target to shrink it.
- A test-coverage floor in CI (90% on 13 Dec 2026).
- `tofu plan` drift detection on all three roots, alerting on any change.
- Model weights pinned by revision and hash.
- Critical and high security patches merged within 14 days.
- The chaos agent's live refusal tests, once there are agents to refuse.
- Each agent's eval, run on a schedule, with its pass rate graphed.

**At every review:** add an "Outcome so far" line to the decisions it covers, move
`state` forward where it is proven, and read the reality log for decisions to change.

**Not urgent, noted:** a crypto-agility decision for post-quantum, ahead of the NCSC 2028
planning date; reading FIOR Interop (due 24 Dec 2026) against the Envoy and OPA decision
logs.

## Reality log

One row per surprise: what happened, what was done, and whether it blocks the next phase.
Keep it here, in the repo, so the next session starts from what really happened.

| Date | Phase | What happened | What was done | Blocks |
|---|---|---|---|---|
| 2026-12-13 | Before | Baseline: 8 of 86 decisions deployed, 419 tests, 90% coverage, no agent code | Playbook written | No |
