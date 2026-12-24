# Incident plan

What Chris does when something looks wrong. Do the steps in order, and don't stop to find the
cause until the last one. If you aren't sure it's an incident, treat it as one: stopping the
agents costs a few hours, not money.

**Revoke at the provider first, replace second, investigate third.** Deleting a key works at
once, from a phone, whatever state the Mac is in. Keep the plan readable without the Mac: this
repository is public, so it opens on any device.

## Step one, always: the kill switch

On the Mac, from the admin account:

```sh
cd /opt/agent-platform/lib && sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.appliance.killswitch on --file /Users/platform/appliance/state/killswitch/data.json
```

It refuses every new request from every agent at once. Then restart the gateway's front door, which
ends any connection an agent already had open:

```sh
sudo -u platform env DOCKER_HOST=unix:///Users/platform/.colima/default/docker.sock /opt/homebrew/bin/docker restart appliance-envoy-1
```

Once B242 is installed, open connections end by themselves within a few seconds, and the restart is
only a second way to be sure. It keeps the gateway's logs. The switch stays on whether or not the
restart works. If it fails before B242 is installed, shut the Mac down.

The kill switch does **not** cancel orders already with the
broker, stop the Mac's own jobs, or stop someone using a stolen key elsewhere. If the first command
fails, or you don't trust the Mac, shut the Mac down. If you are away from it, start with the keys
instead: delete the Trading 212 key, then the Claude key.

## An agent is misbehaving or taken over

Signs: `ops` engaged the kill switch, spend jumps, refusals jump, or the journal holds something
the agent shouldn't have written.

1. **Kill switch on.**
2. **Save the gateway's logs** before anything restarts, because they aren't kept elsewhere:

   ```sh
   for c in appliance-opa-1 appliance-envoy-1 appliance-litellm-1; do sudo -u platform env DOCKER_HOST=unix:///Users/platform/.colima/default/docker.sock /opt/homebrew/bin/docker logs "$c" > ~/incident-"$c".log 2>&1; done
   ```

3. **Revoke what that agent could use:** the Claude key if it has a Claude budget, the Trading 212
   key if it is `execution`. Its own certificate dies within the hour, and is useless while the
   kill switch is on.
4. **Switch that agent off** with `live: false` in `config/agents.yaml`, merge, and run the playbook.
5. **Paste the logs to Claude.** Find what it read that changed its behaviour, and correct its
   threat card.
6. Turn the kill switch off only when the agent is off, or fixed and its card passes.

## The Mac is stolen

Someone who takes it has to unplug it, which locks the disk (FileVault, B28). These steps are for
the case where it wasn't locked. All of them work from a phone.

1. **Trading 212:** delete the API key. This takes the place of the kill switch, which you can't reach.
2. **Oracle:** delete the API key of the user `agent-platform-mac`. The Mac can then read no secret.
3. **Tailscale:** remove the Mac from the Machines page.
4. **Claude:** delete the API key.
5. **Telegram:** revoke the Mac's bot in @BotFather. The watchman's bot is separate and carries on.
6. **Your own sign-ins on that Mac:** sign it out of GitHub, Oracle, Bitwarden and your Apple
   Account, and change your Apple Account and Bitwarden passwords. In Oracle, also delete your
   own customer secret key: it opens the infrastructure's state file, which holds the
   database's ADMIN password, so change that password too.
7. **Report it** to the police on 101 for a crime reference, and to your insurer.
8. **Rebuild** on a new Mac from [setup day](mac-setup.md), make every secret again, then
   [restore the journal](restore.md). The new Mac makes its own root key, so nothing signed by the
   old one is trusted.

## An order nobody meant to place

1. **Kill switch on.**
2. **Cancel what is still open**, in the Trading 212 app. The kill switch doesn't do this.
3. **Delete the Trading 212 API key** in the app.
4. **Leave filled orders alone** until you know what happened. Selling at once can lock in a loss
   and, outside an ISA, can have tax consequences. Whether to sell is your decision, never an agent's.
5. **Compare the app's order history with the journal.** An order the journal doesn't have came
   from somewhere else: someone else has the key, or your Trading 212 sign-in. Change that password.
   An order the journal does have is our bug.
6. **If Trading 212 made the mistake,** contact its support in the app the same day.
7. Before trading again, reconciliation must be clean (B130) and a test must cover the cause.

## A key or password has leaked

1. **Kill switch on** if an agent uses the key.
2. **Revoke it** using the table below, before replacing it.
3. **Make a new one** and store it, then check the provider's usage page for anything you don't recognise.
4. If it was in a commit, revoking is what matters. The repository is public, so assume it was copied.

## Software we use turns out to be malicious

1. **Kill switch on**, and don't run the playbook or `scripts/update-mac.sh`, which install updates.
2. **Shut the Mac down** if the bad version was installed on it. Then revoke **every** key in the
   table, because all of them can be read by the account it ran as.
3. Go back to the last good version in a pull request, and rebuild rather than clean up.

## The journal is damaged, or its backup reports a missing event

Kill switch on, then follow [restoring from backup](restore.md).

## Who revokes what

Chris does all of these. Claude can prepare the replacement but never handles the value.
To replace a Vault secret, run `./scripts/new-secret.sh <name>` and then the playbook.

| Secret | What it opens | Revoke it at | Replace it with |
|---|---|---|---|
| `t212-demo-api` | The demo account | Trading 212 app: Settings, API (Beta), the key, Delete | `new-secret.sh` |
| `anthropic-platform` | Claude, up to $5 a month | Claude Console: API keys | `new-secret.sh`, then the expiry date in `mac/monitoring/rules/platform.yml` |
| `mac-telegram-alerts` | Sending as the Mac's bot | Telegram: @BotFather, `/revoke` | `new-secret.sh` |
| `telegram-alerts` | Sending as the watchman's bot | Telegram: @BotFather, `/revoke` | `new-secret.sh`, then rebuild the watchman |
| `reporting-db-reader` | One status view and one usage view in the reporting database | `scripts/reporting-db.sh reader` replaces it in one go | The same command |
| `tiingo-api` | Share price downloads | Tiingo's website: account, API token | `new-secret.sh` |
| `tailscale-watchman-authkey` | Nothing once used: it works once | Tailscale: Settings, Keys. For a stolen watchman, remove the machine | `new-secret.sh`, then rebuild the watchman |
| The Mac's Oracle key | The five secrets the Mac may read, adding backups and reporting files, reading backups | Oracle Console: the user `agent-platform-mac`, API keys | A new key pair, then [setup step 12](mac-setup.md#12-connect-the-mac-to-vault) |
| Chris's Oracle customer secret key | The infrastructure's state files | Oracle Console: My profile, Customer secret keys | [infra/oci](../infra/oci/README.md) |
| `oci-reporting-admin` (Bitwarden) | Everything in the reporting database | Oracle Console: the database, change the administrator password | Save the new one in Bitwarden |
| Tailscale OAuth client (Bitwarden) | Who may connect to what on the tailnet | Tailscale: Settings, OAuth clients | [infra/tailscale](../infra/tailscale/README.md) |
| The root key | Trust in every agent certificate | It can't be copied off the Mac. Delete it and its pin | Setup step 14 |

## Afterwards

Write it in the playbook's [reality log](day-one-playbook.md#reality-log): what happened, how it was
noticed, what stopped it. If it changes a decision, record a new one. If an alert should have said so
sooner, add the rule.

Practise once a quarter with the restore drill: read one scenario aloud and check you can still
sign in to each provider it names from your phone.
