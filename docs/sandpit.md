# The sandpit

A second copy of the gateway, the agents and the Mac's own pages, in its own small virtual machine on the Mac (decision
B419). Break it as much as you like. The live side is a different machine, run by a different account.

It has made-up keys, an empty journal and a stand-in that answers for the models. Once it has
downloaded what it needs, it can reach neither the internet nor the rest of the Mac.

Run everything from your own account, in `~/agent-platform`, without `sudo`.

| Command | What it does |
| --- | --- |
| `scripts/sandpit.sh up` | Starts it and tests its walls. The first time downloads a few GB |
| `scripts/sandpit.sh attack` | Runs the nightly attack against it |
| `scripts/sandpit.sh check` | Runs the gateway test, asks for each of the Mac's own pages, then runs the attack. It turns its own kill switch on and off |
| `scripts/sandpit.sh stop` | Stops it and gives the memory back |
| `scripts/sandpit.sh reset` | Throws away your changes and its journal |

## Things to try

**1. Watch every lock hold.** Run `attack`. Each line it tries is something no agent should be able
to do. All of them should be refused.

**2. Loosen a lock and watch the attack find it.** Open `~/sandpit/appliance/generated/opa/data.json`,
find `"chaos"`, and change its `"egress": []` to `"egress": ["latent.space"]`. This gives the attacker
a website. Then:

    scripts/sandpit.sh reload
    scripts/sandpit.sh attack

One line now says `GOT THROUGH`. The request still goes nowhere, because the sandpit has no way out,
but the gateway let it past, which is the thing that matters on the live side. `reset` puts it back.

**3. Pull the kill switch.** `scripts/sandpit.sh switch on`, then `attack`. It won't run, because the
gateway now refuses everything, even what is normally allowed. `switch off` releases it.

**4. Issue a certificate by hand.** `scripts/sandpit.sh certificate news` shows the pass an agent gets:
the name in it, who signed it and when it stops working. Then try `certificate research`, an agent
that is switched off.

**5. Break the thing that decides.** With the sandpit running:

    DOCKER_HOST=unix://$HOME/.colima/sandpit/docker.sock docker stop appliance-opa-1
    scripts/sandpit.sh attack

The part that decides is gone, so the gateway says no to everything. `up` starts it again.

## What the installer does with it

Each install first builds a second sandpit of its own (`~/sandpit-rehearsal`) from exactly the
version you approved, runs the gateway test and the attack there, and throws it away (B420). If
either fails, the live side isn't touched. Yours is stopped to make room; `up` brings it back as you
left it. You can run the same two checks on yours with `scripts/sandpit.sh check`.

## What it can't show you

- **The pages in your browser.** They run and are checked, but it opens no port on the Mac, so you
  can't open them.
- **The Mac's own side.** Its settings, timed jobs, delivery of secrets, security chip and backups
  aren't in it, and neither are Oracle or the watchman.
- **How good a model is.** The stand-in gives the same sentence to every question.
- **A determined attacker.** The walls stop accidents. Someone who already controls your own account
  could take them down, because it is all one Mac.
