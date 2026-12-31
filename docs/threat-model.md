# Threat model

What could go wrong on this platform, what stops it, and what risk is left. Written on
23 December 2026, with one agent live (`ops`) and no money at stake.

It has two parts. This page covers what the agents share. Each agent also has a **threat
card** in [config/agent-threats.yaml](../config/agent-threats.yaml), which it must pass before
it goes live (B155).

## The check before an agent goes live

1. **Fill in a card** in the pull request that gives the agent its access. Copy the shape of
   `ops`. CI asks for a card as soon as an agent has a website, a service, a Claude budget or the
   broker.
2. **Say what it reads that someone else can write.** Web pages, emails, log lines and another
   agent's notes all count. Assume that text will try to give the agent orders.
3. **Say the worst it could do** if its model did exactly what an attacker wanted. If the answer
   involves money, a secret or a message sent in Chris's name, reduce its access first.
4. **Answer all ten risks** below. "The prompt tells it not to" is not a defence. Name what the
   code, the gateway or the container refuses, and the test that proves it.
5. **List what is still to do** under `before_live`. CI refuses `live: true` in
   [config/agents.yaml](../config/agents.yaml) (B165) until that list is empty.
6. **On the Mac**, run `scripts/gateway-test.sh` with the kill switch on, then the agent's own
   drill. Going live is Chris's decision.

If the agent's access changes later, CI fails until the card has been gone through again.

## What is worth protecting

| What | Where | If it is lost or misused |
|---|---|---|
| Money | Trading 212. Demo only today; £30 a month once live (B95) | Bad trades. No key may ever withdraw (X7) |
| The journal | One file on the Mac, copied nightly to Oracle (B39, B132) | The record of every decision and order |
| Secrets | Oracle Vault, with working copies on the Mac (B5, B80) | See [suppliers](#suppliers) for what each one opens |
| The `platform` account | The Mac | It holds the secrets' working copies, signs agent certificates and can turn the kill switch off |
| Chris's admin account and sign-ins | The Mac, phone and Bitwarden | Everything |

## Who might attack, and how

| Who | How they get in | Likelihood |
|---|---|---|
| Anyone who writes something an agent reads | Orders hidden in an article, email or log line | High, from the day an agent reads the web |
| Someone who compromises software we use | A poisoned package, image, model or GitHub action | Medium; this is how platforms like this one get attacked |
| Nobody: a model that is simply wrong | A confident bad answer or a loop | High; the local model gave some in its first tests |
| A thief | Takes the Mac or the phone | Low |
| Someone on the internet | Scans for an open port | Low; nothing listens to the internet at home or in Oracle (B4) |

## The boundaries

An agent can reach only Envoy. Envoy checks its certificate and asks OPA about every request,
and OPA refuses anything not on the list, or everything if the kill switch isn't clearly off
(B49, B150, B151). Three things sit **outside** that boundary, so the kill switch doesn't stop them:

- jobs on the Mac that aren't agents: backups, the reporting copy, share prices, secrets;
- orders already with the broker, which have to be cancelled in Trading 212;
- a stolen key used from somewhere else, which has to be revoked where it was issued.

## The ten risks

The [OWASP Top 10 for Agentic Applications](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications/)
(December 2025), as they apply to the parts all agents share.

| Risk | What it would look like here | What the platform does | What is left |
|---|---|---|---|
| ASI01 Agent Goal Hijack | An article tells an agent to praise a share | Raw web text never reaches a deciding agent, only short dated claims (B115, not built yet). Injection cases are in the model eval (B55) | A false claim in a real article |
| ASI02 Tool Misuse and Exploitation | An agent uses an allowed route in a harmful way | Exact hosts and routes per agent (B47, B150), result sizes capped (B116), spend capped twice at $5 (B50) | An allowed website can still be sent data. Keep each list short. Where the gateway fetches the pages (B350), only an address can carry it, and each one is logged |
| ASI03 Identity and Privilege Abuse | A stolen certificate, or one agent posing as another | One-hour certificates from a key that can't leave the Mac's chip (B6), signed requests (B48), one broker agent at most | Whoever controls the `platform` account can issue certificates (B83) |
| ASI04 Agentic Supply Chain Vulnerabilities | A poisoned package, image or model | Everything pinned by hash or digest and scanned (B12, B20, B42, B81). No agent installs plugins or tools while running | Model weights aren't pinned (open item 5) |
| ASI05 Unexpected Code Execution | A model's answer gets run as code | No agent has a shell or runs model output. Containers are read-only with no capabilities (B42) | A flaw in Docker or macOS itself |
| ASI06 Memory and Context Poisoning | A bad note shapes later runs | Fresh start every run (B114), dated items that expire (B117), a hash-chained journal (B39) | A bad note lasts until it expires |
| ASI07 Insecure Inter-Agent Communication | A forged message between agents | Agents never talk directly; the journal records which agent wrote each event (B150) | `ops` reads the logs, so its search must keep leaving out what agents write (B166) |
| ASI08 Cascading Failures | One fault spreads, or a loop spends money | Rate, turn and spend limits; refuse on any doubt; one kill switch for all agents | One Mac runs everything |
| ASI09 Human-Agent Trust Exploitation | A persuasive note leads Chris to do the wrong thing | Alerts come from plain rules, not models (B99). Agents can't ask for approvals | Read an agent's note as an opinion, and the alert as the fact |
| ASI10 Rogue Agents | An agent drifts from its job | Narrow access, everything journalled, and an off switch for each agent (B165) | Slow drift needs evals on a schedule, which are being built |

## Suppliers

| Supplier | What it can see or do | If it fails or is breached |
|---|---|---|
| Oracle Cloud | Vault secrets, the journal's backups and reporting copy, the watchman | Working copies on the Mac carry on. Replace every secret |
| Anthropic | What agents send to Claude: alerts and log lines today. Holds the prepaid credit | Triage falls back to the local model. At most the workspace's $5 a month |
| Trading 212 | The account and its orders | Runs halt until it answers. The app still works |
| Tailscale | Which devices are connected, not their traffic. Its admin could let a device in | The Mac and watchman lose touch and both alert. Nothing is exposed |
| GitHub | The code, which is public. A bad merge reaches the Mac at the next install | Nothing on the Mac changes until Chris has seen the list and typed the Mac password (B220). That is a check on what goes in and when, not a code review |
| Telegram | The text of alerts and notes | Grafana still shows alerts. Nothing accepts orders by Telegram |
| Tiingo | Which shares we ask about | The strategy tests keep the prices they have |
| Hugging Face (`mlx-community`) | Supplies the local model | The copy on disk carries on |
| Homebrew and Docker Hub | Supply the software | What is installed carries on |

## Attack testing and outgoing traffic

Both questions came from the old project, which had no Mac. The answers are B156 and B157. B252 adds the requests the gateway allowed.

- **We attack our own gateway, never Oracle.** Scripts try what should be refused after every
  change. Oracle's rules rule out scheduled tests: a form five working days before testing our own
  resources, approval before testing its services, and one test a year per service
  ([Oracle's policy](https://www.oracle.com/corporate/security-practices/testing/cloud/)).
- **The chaos agent does it every night** (B185 to B188), once it is live, from inside a container
  like any other agent's. It proves these doors are shut to an agent with no access. It doesn't show
  that an agent with more access keeps to it, which the policy's own tests in CI cover.
- **We watch where agents leave, not everything the Mac does.** Agents have a short list of places
  to go, so a refusal means something. A Mac that a person also uses talks to hundreds of places.
- **What the gateway allowed is kept as well** (B252), for 30 days, to look back at what an agent did.
  Nothing raises an alert from it.

## Accepted risks

| Risk | Why it is accepted | What limits it |
|---|---|---|
| The Mac's Oracle key is an RSA key in a file, not in the Mac's chip (B59) | Oracle only takes RSA keys and the chip holds only P-256 | FileVault, readable by one account. It reads five named secrets, can add files to the reporting bucket, and can read backups but not change them. Revoked by deleting one key in Oracle |
| The `platform` account is a single point of failure (B83) | Splitting it would mean several accounts that all have to trust each other | It isn't an administrator, nobody signs in to it, and agents can't reach it |
| Any program on the Mac can use the route to Trading 212 | Tailscale's rules work per device | It reaches one demo site and is useless without the key |
| Any program on the Mac can open the home and learning pages, and try to sign in to the roadmap or the digest | They answer on the Mac itself, and a browser can't prove which program it is | The pages hold nothing secret. The roadmap and the digest need a password and slow down guesses. One can change only its own list, the other only your ratings (B232, B240, B241) |
| Someone on the private network, with one of the owner's devices or a stolen sign-in, reaches the one address (B365) | It is a way in from another device, which the pages did not have | The network lets only the owner's devices reach it. It asks for a passkey or password and then the other, locks after three wrong tries, and signs out after 15 minutes unused. Behind it, so far, is one page that takes no orders, and it can't approve an install |
| One Mac on Wi-Fi with no backup power (B15, B57) | A stop costs time, not money | The watchman says so within 5 minutes |

## Open items

Found while writing this. None blocks a read-only agent; each says when it starts to matter.

| # | What | Matters from |
|---|---|---|
| 1 | **Refusals left no lasting record.** They were logged only inside the containers and went when one was replaced | Closed on 23 December 2026 by B157: they are kept in Grafana for 30 days |
| 2 | **Journal access is all or nothing.** An agent with the `journal` service can add its own events and also read everyone's, orders included | Fixed by B166: an agent that reads the web gets `journal-own`, once that is installed on the Mac |
| 3 | **An agent's words can reach `ops`.** `platformd` logs each event's text, and `ops` reads log lines that contain words such as "error". Code still limits what `ops` can do about it | Fixed by B166, once that is installed on the Mac |
| 4 | **The trading agent will hold its own key.** The check before each trade (X4) will run in the same container as the key, so code that took over the container could skip it. Settled by B163, built but switched off: the gateway holds the key and checks each order | Paper orders on the demo account (6c). Switch it on first |
| 5 | **Model weights aren't pinned** to a revision or hash | Now, at each new download |
| 6 | **Per-agent Claude limits are kept by the agent's own code.** The gateway enforces only the shared $5 (B50) | A second agent with a Claude budget |

## Compared with Fior

Fior sells a gateway that governs AI agents. Its public material describes these capabilities
([product listing](https://cybersectools.com/tools/fior-ai-gateway), read on 23 December 2026;
the full feature list needs an account, so this may miss some).

| Fior's capability | Here |
|---|---|
| Checks agents at the network boundary, before they act | Yes: Envoy and OPA |
| Signed credentials for each agent, with post-quantum cryptography | Signed and one hour long, but P-384 rather than post-quantum. A decision is due before the NCSC's 2028 planning date |
| Judges each request by identity, authority and context | Identity and authority, yes. Context only through the kill switch; trading hours come with B122 |
| Revokes an agent, and all agents from the same source, at once | The kill switch refuses every new request at once, and ends open connections within seconds (B242). Stopping only one (B165) takes a reviewed change and a playbook run |
| Finds agents nobody approved | Partly: an unknown agent gets no certificate, and the nightly check reports unexpected listeners. Nothing looks for programs calling AI services from the Mac |
| Tamper-evident audit trail of checks, decisions and revocations | The journal is tamper-evident, but the gateway's decisions aren't in it (open item 1) |
| Shares events with other security tools (Fior Interop, open source) | Not needed: there are no such tools here |

The useful gaps are the audit trail of refusals and a quick way to stop one agent.

## When to look at this again

When an agent is added or gains access (CI insists), before any key may place orders, after any
incident, and at the yearly standards check.
