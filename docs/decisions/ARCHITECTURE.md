# Architecture decisions, by principle

Made from `config/principles.yaml`, `config/risks.yaml` and the domain files by `python -m agent_platform.principles --write`. Do not edit it by hand.

These 80 decisions are the ones the platform's design rests on. Each sits under the one principle it serves most. The whole record, with why each was made and what was rejected, is [DECISIONS.md](../../DECISIONS.md). Smaller choices are in [CHANGES.md](CHANGES.md).

## Safety

### 1. No agent is trusted to limit itself

Everything an agent asks for passes one gate, which decides by who is asking and what for.

| Decision | What it says |
|---|---|
| B7 | Three programs make the gateway, Envoy, Open Policy Agent and LiteLLM. |
| B47 | One reviewed file says which sites, money and services each agent gets. |
| B49 | Agents can reach only the gateway, and any doubt counts as no. |
| B150 | Agents use a short fixed list of the Mac's own services, and only you can release the kill switch. |
| B345 | The platform sends email only through the mail gate, and only the types, accounts and addresses on a reviewed list. |
| B350 | For agents moved to the new route, the gateway fetches the web pages itself, and only reading is allowed. |

Accepted against this principle:

- **R1. One address for every page of the app** (B381). Moving between pages on a phone has to be seamless, and a port for each kind of page is not. Looked at again on 2027-01-25.

### 2. When in doubt, no

A missing answer, a failed check or a broken part refuses the action.

| Decision | What it says |
|---|---|
| B130 | The books are checked before every run, and a mismatch halts it. |
| B151 | The kill switch is looked at on every request. |

### 3. Every agent has its own short-lived identity and the least access its job needs

An agent's pass lasts an hour, names only that agent, and a new agent starts switched off.

| Decision | What it says |
|---|---|
| B6 | Each agent's identity comes from a key sealed in the Mac's chip, in certificates that last an hour. |
| B27 | The platform runs from its own account, and yours is only for administering the Mac. |
| B46 | The sealed key signs off a day key, which issues the agents' one-hour certificates. |
| B61 | The Mac can read only the secrets it has been given by name. |
| B155 | Every agent with any access has a written card of what could go wrong and how it is stopped. |
| B165 | Each agent has its own on and off switch, and a new one starts off. |

### 4. A stop that always works

Any agent or check can pull it, and only the owner can release it.

| Decision | What it says |
|---|---|
| B104 | The one thing ops can do is turn the kill switch on. |
| B221 | The installer turns the kill switch on first, and off again only if every check passed. |
| B242 | The kill switch also closes connections already open, and none lasts over two minutes. |
| B263 | If more than $1 goes on Claude in a day and spend is high, ops turns the kill switch on whatever the model says. |

### 5. Nothing listens to the internet

Neither the Mac nor the cloud accepts a connection from outside the private network.

| Decision | What it says |
|---|---|
| B4 | Your machines join one private network, and nothing at home or in Oracle is open to the internet. |
| B40 | Services on the Mac answer only the Mac, apart from two shown to your private network. |
| B56 | You use the Mac at its own keyboard, with remote login off. |
| B365 | The Mac's pages are to have one sign-in, with Face ID and a password, and Oracle keeps its own. Not built yet. |

### 6. Secrets have one master copy

Working copies exist only where a job needs them, and agents never see them.

| Decision | What it says |
|---|---|
| B5 | Oracle's vault holds the master copy of every secret the platform uses. |
| B80 | The Mac fetches secrets at start-up, daily and at each install, and puts each where only its user can read it. |

Accepted against this principle:

- **R6. A mail sign-in kept on the Mac could also read the mailbox** (B346). One of the two mail providers offers no sign-in that can only send, and the other's sign-in cannot be written back to the vault. Looked at again on 2027-01-25.

## Evidence

### 7. Watched from outside, and tested by attack

No machine reports its own death, and a control counts only once something has tried to break it.

| Decision | What it says |
|---|---|
| B1 | The Mac does the work, and Oracle watches, keeps backups and holds reports. |
| B9 | The Mac and a small Oracle machine watch each other. |
| B99 | Alerts are either urgent, sent at once, or kept for the daily digest. |
| B156 | Attack testing means your own scripts trying what should be refused, on your own machines. |
| B185 | The chaos agent tries every night what no agent should be able to do. |

Accepted against this principle:

- **R7. Some limits have never been tried for real** (B50, B239). A test can show a setting is present without showing that it stops anything. One spending limit turned out never to have worked. Looked at again on 2027-01-18.

### 8. The record cannot be quietly changed

What every agent did is kept in a journal that only grows and shows tampering, with a copy held elsewhere.

| Decision | What it says |
|---|---|
| B39 | The journal can only be added to, and shows if history was changed. |
| B132 | The journal is backed up at 03:30 and the copy is checked by restoring it. |
| B129 | Every order is written down before it is sent. |

## Change

### 9. Everything is code, reviewed and tested, and safe to publish

The live system changes only with the owner's yes, and anything new that the sandpit can run is tried there first.

| Decision | What it says |
|---|---|
| B14 | The repository is public. |
| B154 | Claude merges without asking only when checks pass, nothing live changes and nothing needs your decision. |
| B220 | One command installs merged changes, and your Mac password is your yes. |
| B231 | Security fixes have deadlines, and a nightly check looks for known flaws. |
| B233 | The app never starts a build. |
| B246 | Every check on a change must pass before it merges. |
| B262 | The platform is to run approved scripts by itself, with you approving risky changes. The running of them is not built yet. |
| B419 | A sealed copy of the gateway and agents on your Mac is there to try things in. It is started when you want it. |
| B420 | Each install is tried in a sandpit of its own first, and stops there if the gateway or the attack fails. |
| B428 | A change to risky code must show that its tests notice small deliberate faults. It is advice until 14 January 2027. |
| B430 | Oracle's test notice waits for your Send again, on the sign-off page in the app. |

Accepted against this principle:

- **R2. Installs approved from a phone, by a program with admin rights that waits on the Mac** (B290, B335, B336, B337). An install can be approved away from the keyboard. The phone can also approve a change to the locks. Looked at again on 2027-01-11.
- **R4. A description of the platform is held in a ServiceNow instance the owner does not control** (B18, B360). Learning ServiceNow needs a real instance. Looked at again on 2027-01-25.
- **R5. Parts of a change are first run for real on the live Mac** (B220, B221, B420). The sandpit rehearses only what runs in containers. The Mac's own settings, timed jobs, secret delivery, backups and the cloud side are still first run for real on the live system. Looked at again on 2027-01-11.

### 10. Each fact is written once

Decisions an architect would defend are recorded with what was rejected. Details live beside the code.

| Decision | What it says |
|---|---|
| B62 | Every live decision points to its test, or says how a person checks it. |
| B180 | There is a learning area with a map and a page for each part, for someone who doesn't write code. |
| B285 | There are nine domains, each with one file. |
| B416 | The principles are thirteen, written once in one file, and the README's list is made from it. |
| B417 | Only an architecture decision gets a row in the record, under one principle. Smaller choices go in the change log. |
| B418 | A new decision must name its principle, and one that bends a principle goes in the risk log with a date to look again. |
| B183 | Every live decision is explained, or listed with why it is left out. |
| B254 | Every change must name its roadmap item, or say why it has none. |

## Work

### 11. The cheapest capable worker does the job

Plain code first, then the local model, then Claude. A job moves only on a test that shows all three side by side.

| Decision | What it says |
|---|---|
| B11 | The model is served by vllm-metal. |
| B103 | The ops agent reads measurements and logs, writes a digest and has a small Claude budget. |
| B107 | Work is to go to free capacity first, then the Mac, then paid models. Not built yet. |
| B114 | Every run starts fresh. |
| B171 | Code marks an agent's answers, and every case keeps a good and a bad answer to prove the marking. |
| B215 | Local models read and sort, code scores, and Claude only judges. You approve each job that moves. |
| B274 | Judging a whole idea went to Claude, and there is one harness for every job. |
| B421 | Claude checks each explanation you write until the Mac's model, which learns from those checks, marks well enough alone. |
| B423 | Once a month code maps the whole local model field and sorts it into four groups. |
| B424 | Once a month one subject is to be looked into properly, with one question to Claude. Built and switched off. |
| B425 | The map's page lists what the AI scout found about models, copied by the Mac's own code. |
| B426 | One command tests every agreed model, puts the best two through the harness, and saves the scores as the baseline. |
| B427 | The Mac's model was to put each model on a list. Replaced by B432, before it was ever switched on. |
| B429 | How the Mac's model was asked about a maker's page. Replaced by B432. |
| B431 | You can ask a scout about its own work: code answers first, then the Mac's model, and Claude by a file you paste. Not built yet. |
| B432 | Claude puts each model on a list, test now, later, compress first or discount, and the map shows a new one as waiting for Claude. |

### 12. Measure first, and optimise only what a measurement shows

Every limit is enforced in code. Spare capacity is not a problem to be solved.

| Decision | What it says |
|---|---|
| B8 | Measurements and logs are kept on the Mac and shown in Grafana. |
| B50 | Claude spend is capped at $5 a month across all agents. |
| B120 | Every limit is enforced in code and tested, and every resource is measured. |
| B230 | Being under a target shows free time and is not an alarm. |
| B115 | Agents are to hand each other short typed records, never whole documents. Not built yet. |
| B422 | Each measure says what closes its loop, and a daily check says when nobody is acting on it. |
| B433 | Code works out the memory the containers need every night, and you approve any change. |
| B434 | The containers' virtual machine has 7 GB, and each limit comes from two weeks of use. |
| B435 | Bonsai 2.5 27B answers for every agent, in up to 15 GB, and the model before it is one setting away. |

## Size

### 13. Small enough to explain

The owner can explain every part. A part that is built twice, or cannot be explained in a page, is merged or removed.

| Decision | What it says |
|---|---|
| B380 | The Mac's pages are to become one app for iPad and iPhone, built after the harness work. Not built yet. |
| B381 | The app is to have one address, with other guards in place of a separate port for each page. Not built yet. |
| B405 | There is no machine learning or graph database for now. |
| B436 | Every page of the app has a chat that the Mac's model answers, and you can save it to a folder on the Mac for Claude. |

## Other risks accepted

- **R8. Oracle may take back a free machine that sits idle** (B19, B108). The exemption for this kind of account is reported and not documented, and the watchman is larger than its work needs. Looked at again on 2027-01-11.
