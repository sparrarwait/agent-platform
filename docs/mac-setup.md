# Mac mini setup day

This is the detail for waves 1 to 4 of the [day one readiness playbook](day-one-playbook.md), which sets how each step is tested and repaired.

Copy and paste, top to bottom. Budget about two hours, most of it waiting for downloads.
Every step from step 5 on is safe to re-run. The order matters: Tailscale comes before
OCI, because the watchman joins the tailnet the moment it boots, and the OCI secrets go
in between the two halves of the OCI apply.

You need: the Mac on Wi-Fi with its own keyboard and screen (they stay: that is how you
run the Mac, decision B56) and Bitwarden open on your phone.

## 1. Setup Assistant

- Language and region: United Kingdom.
- Wi-Fi: join your home network.
- Create the **admin account**. This is your account; pick any name. Use a long password
  and save it in Bitwarden. Do not create a second account here: the playbook creates the
  platform account.
- Apple Account: optional. If you sign in, turn **off** "Allow my iCloud account to unlock
  my disk" when asked.
- Location Services: off. Analytics: share nothing. Screen Time and Siri: skip.

## 2. Update macOS

System Settings > General > Software Update. Install everything and restart.

## 3. Turn on FileVault

System Settings > Privacy & Security > FileVault > Turn On.

Choose **Create a recovery key and do not use my iCloud account**. Write the recovery key
on paper and store it in Bitwarden as a secure note. It must never go in a file on any
computer. Wait for encryption to finish (the bootstrap checks this and stops otherwise).

## 4. Lock the screen when you walk away

You run the Mac at its own desk, so the screen lock is what stops anyone else using your
admin account. System Settings > Lock Screen:

- "Start Screen Saver when inactive": 5 minutes.
- "Require password after screen saver begins or display is turned off": **Immediately**.

Use this account only to look after the Mac. Day-to-day web browsing and email belong on
another device, because anything the admin account opens runs next to the agents' data.

Leave Remote Login (System Settings > General > Sharing) **off**. The playbook keeps it
off, and the attestation fails if anything listens for SSH.

Turn **AirPlay Receiver** off (System Settings > General > AirDrop & Handoff). It listens on
the network too, and the playbook's own setting may not stop it on current macOS.

## 5. Run the bootstrap

Open Terminal and paste:

```sh
xcode-select --install
```

Click Install and wait for it to finish.

Install Homebrew from its signed installer package: open
<https://github.com/Homebrew/brew/releases/latest>, download the `.pkg` file, and
double-click it. macOS checks Apple's signature and notarisation before it runs. (The
bootstrap deliberately does not run Homebrew's `curl | bash` installer: CI's Semgrep scan
blocks that pattern, because it runs unverified code from the internet.)

Then:

```sh
git clone https://github.com/sparrarwait/agent-platform.git ~/agent-platform
cd ~/agent-platform
./mac/bootstrap.sh
```

It installs the packages in
[mac/Brewfile](../mac/Brewfile), the locked Python environment, then runs the Ansible
playbook. Type your password when it asks for the "BECOME password". It ends by running
the attestation suite, which must print `All checks passed.`

To see what the playbook would change without changing anything:

```sh
uv run ansible-playbook -i mac/ansible/inventory.yml mac/ansible/site.yml --ask-become-pass --check --diff
```

## 6. Prove the attestation catches drift

This is increment 1's "done when". Turn the firewall off, check it is reported, turn it back on:

```sh
sudo /usr/libexec/ApplicationFirewall/socketfilterfw --setglobalstate off
(cd /opt/agent-platform/lib && sudo /opt/homebrew/bin/python3.12 -E -s -m agent_platform.host.attest) ; echo "exit code $?"
sudo /usr/libexec/ApplicationFirewall/socketfilterfw --setglobalstate on
sudo /usr/libexec/ApplicationFirewall/socketfilterfw --setstealthmode on
(cd /opt/agent-platform/lib && sudo /opt/homebrew/bin/python3.12 -E -s -m agent_platform.host.attest) ; echo "exit code $?"
```

Expect `FAIL  Firewall is on`, `FAIL  Firewall stealth mode is on` and a non-zero exit code
from the first run, then `All checks passed.` from the second. Turning the firewall off also
turns stealth mode off, and turning it back on does not restore it.

## 7. Apply the GitHub repository settings

This puts the live repo's settings under OpenTofu's control, from
[infra/github](../infra/github) (decision B22). The first apply imports what already exists.

```sh
gh auth login
cd ~/agent-platform/infra/github
export GITHUB_TOKEN=$(gh auth token)
tofu init
tofu providers lock -platform=darwin_arm64 -platform=linux_amd64
tofu plan
tofu apply
unset GITHUB_TOKEN
```

State for this step and the next is in Oracle's state bucket (B133). On a replacement Mac,
sign in to Oracle (step 9), run `./scripts/oci-state-to-bucket.sh --credential-only` and
give `tofu init` the `-backend-config` it prints. If the bucket itself is new, keep state
local first with the `backend_override.tf` from [infra/oci/README.md](../infra/oci/README.md).

Read the plan before typing `yes`: it should only change repository settings, with nothing
to destroy. If `git status` shows a change to `infra/github/.terraform.lock.hcl`, commit it
on a branch and open a pull request.

## 8. Join Tailscale

The OCI watchman and the later steps all talk over the tailnet, so it comes first. Follow
"Apply" in [infra/tailscale/README.md](../infra/tailscale/README.md) from your admin
account: create the OAuth client, then `tofu init`, `tofu plan` and `tofu apply`. The
first apply replaces Tailscale's default allow-all policy, so it must happen before any
device is tagged. Then join the Mac:

```sh
sudo brew services start tailscale
sudo tailscale up --advertise-tags=tag:mac
```

The first run of the playbook moves this service from Homebrew's job to
`dev.agent-platform.tailscaled`, which runs a root-owned copy of the program (B30). Don't use
`brew services` for Tailscale after that. To go back by hand, at the Mac:

```sh
sudo launchctl bootout system/dev.agent-platform.tailscaled
sudo rm /Library/LaunchDaemons/dev.agent-platform.tailscaled.plist
sudo brew services start tailscale
```

`tailscale status` should list this Mac as a tagged device, plus your own devices.

## 9. OCI, part 1: everything except the watchman

The watchman reads its Tailscale key from the Vault once, when it first boots, so the
Vault and its secrets must exist first. In the Bitwarden app, create a login item named
`oci-reporting-admin` with a generated password of 20 to 30 letters and numbers: at least
one upper case letter, one lower case letter and one number, and not containing "admin".
You paste it into the Terminal in the next part, so Bitwarden's command line isn't needed.

First check that the Oracle account really is on Pay As You Go: in the console, **Billing &
Cost Management > Upgrade and Manage Payment** shows the plan type. On the free tier the NAT
gateway limit is 0 and the apply stops part way. An upgrade can take a day or two.

From your admin account, follow "Apply from the Mac" in
[infra/oci/README.md](../infra/oci/README.md) steps 1 to 3, but run the first apply
without the watchman:

```sh
tofu apply -exclude=oci_core_instance.watchman
```

Then finish step 3 there (`oci-attest.sh` reports the watchman as missing at this
point; everything else should pass) and move the state to the bucket.

## 10. Create the secrets

Sign in to Oracle as in step 9, then create all five. The script asks for each part, hides
what you paste and checks its shape before sending it. Notes on where each one comes from
are in "Secrets the Mac reads" in [infra/oci/README.md](../infra/oci/README.md).

```sh
cd ~/agent-platform
./scripts/new-secret.sh mac-telegram-alerts          # the Mac's own bot (B99)
./scripts/new-secret.sh telegram-alerts              # the watchman's bot
./scripts/new-secret.sh anthropic-platform           # the Claude key, from a $5-limited workspace
./scripts/new-secret.sh t212-demo-api                # Practice account key and secret
./scripts/new-secret.sh tailscale-watchman-authkey   # see below
```

Make the watchman's auth key last, because Tailscale only shows it once: in the Tailscale
admin console, **Settings > Keys > Generate auth key**, one-off, pre-approved, tag
`tag:watchman`. Paste it straight into the script and don't save it anywhere else.

## 11. OCI, part 2: the watchman

Now the full apply creates the watchman, which fetches its key and joins the tailnet:

```sh
cd ~/agent-platform/infra/oci
tofu init -backend-config="$HOME/.config/agent-platform/oci-backend.hcl"
tofu apply
cd ~/agent-platform && ./scripts/oci-attest.sh   # every line should say PASS
tailscale status | grep watchman                 # within about 5 minutes
```

If the watchman hasn't joined after 10 minutes, check the secret's name. If you have to
rebuild it, follow "Administering the watchman" in
[infra/oci/README.md](../infra/oci/README.md): it may need a new Tailscale key first.

## 12. Connect the Mac to Vault

The Mac reads its three runtime secrets (the Claude key, the Trading 212 demo key and its
own Telegram alert bot) from OCI Vault as its own OCI user. That user can read those three, the
reporting database's read-only login (B144), the share price key (B146) and nothing else (decisions B59, B61, B80, B99). The bootstrap already made the Mac's key pair and printed the public half.
Print it again:

```sh
sudo cat /Users/platform/.oci/oci_api_key_public.pem
```

Give OpenTofu the Mac's public key and apply again, from your admin account, signed in
as in step 9:

```sh
export TF_VAR_mac_api_public_key="$(sudo cat /Users/platform/.oci/oci_api_key_public.pem)"
tofu -chdir=infra/oci apply
```

Save the public key where OpenTofu reads it every time (git ignores the file). Without it,
an apply from a new Terminal window would plan to delete the Mac's key, and the Mac would
lose its secrets:

```sh
jq -n --arg k "$TF_VAR_mac_api_public_key" '{mac_api_public_key: $k}' > ~/agent-platform/infra/oci/local.auto.tfvars.json
```

If the Mac ever makes a new key pair, run the `export` line and this one again before applying.

Then print the three values the Mac needs:

```sh
tofu -chdir=infra/oci output -raw mac_user_id; echo
tofu -chdir=infra/oci output -raw vault_id; echo
awk -F= '/^\[agent-platform\]/{s=1;next} /^\[/{s=0} s&&$1=="tenancy"{print $2}' ~/.oci/config
```

Put them in `mac/ansible/host_vars/localhost.yml`, a file git ignores
(identifiers stay out of the public repo):

```yaml
oci_user_ocid: <mac_user_id>
oci_tenancy_ocid: <tenancy OCID>
oci_vault_id: <vault_id>
```

Then re-run the playbook and check the fetch:

```sh
cd ~/agent-platform
uv run ansible-playbook -i mac/ansible/inventory.yml mac/ansible/site.yml --ask-become-pass
sudo tail -n 3 /var/log/agent-platform/secrets.log
```

Expect `Delivered 4 secret file(s).` (the Claude key, the `execution` agent's Trading 212
key, and the Telegram bot's token and chat ID for Alertmanager). If it says `HTTP 404`, that secret has not been
created yet, or the public key has not been applied. The fetcher tries again every five
minutes and never prints a secret's value.

## 13. Monitoring over Tailscale

The bootstrap already started node metrics, the heartbeat and the Prometheus,
Alertmanager, Loki and Grafana stack, with the alert rules and four dashboards from the
repo (B99, B100). They all listen on 127.0.0.1 only. The Mac joined Tailscale in step 8, so publish just two of them to
the tailnet. The policy lets only you reach Grafana, and only the watchman reach metrics.

```sh
sudo tailscale serve --bg --tcp=3000 tcp://localhost:3000   # Grafana, for you
sudo tailscale serve --bg --tcp=9100 tcp://localhost:9100   # Mac metrics, for the watchman
sudo cat /Users/platform/monitoring/secrets/grafana_admin_password
```

Open `http://<mac-name>:3000` on the Mac (`http://localhost:3000`) or your phone and sign in as `admin` with that
password. Save it in Bitwarden.

Check that the heartbeat would send what you expect:

```sh
cd /opt/agent-platform/lib && sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.host.heartbeat --url http://watchman:9101/heartbeat --dry-run
```

Prove the two alert tiers (B99). The urgent test alert must reach your phone through the
Mac's own bot; the digest one must not:

```sh
am() { sudo -u platform env DOCKER_HOST=unix:///Users/platform/.colima/default/docker.sock \
  HOME=/Users/platform /opt/homebrew/bin/docker exec monitoring-alertmanager-1 \
  amtool --alertmanager.url=http://localhost:9093 "$@"; }
am alert add SetupDayTest tier=urgent --annotation='summary="Setup day: urgent test"'
am alert add SetupDayDigest tier=digest --annotation='summary="Setup day: digest test"'
am alert query    # both listed; only the urgent one arrives on Telegram, within a minute
```

The test alerts expire on their own after a few minutes, and the urgent one then sends
its recovery message. If nothing arrives, check `secrets.log` for the
`mac-telegram-alerts` delivery, and that Alertmanager can read
`/Users/platform/monitoring/secrets/alertmanager` from inside Colima
(`am config show` loads, and `docker logs monitoring-alertmanager-1` has no permission
error).

## 14. Create the root of trust and start the appliance

The platform's root key lives in the Mac's Secure Enclave and can never be copied off it
(decisions B6, B46). The playbook builds the helper that uses it, has a background service make
the key once, and pins the public half where only root can change it (B83). Don't make the
key from Terminal: the chip ties a key to where it was made, and a background service can't
use one made in Terminal.

The run prints the root public key. Paste it to Claude: it goes in the repo as
[config/identity/root.pub](../config/identity/root.pub), the pinned trust anchor for verifiers elsewhere (a public key is safe to publish). If the Mac is ever replaced,
a new root is created the same way and both pins change. To replace the key on this Mac, delete
both halves and re-run the playbook:

```sh
sudo rm -f /Users/platform/identity/root.key /opt/agent-platform/identity/root.pub
```

Add the watchman's tailnet address to `mac/ansible/host_vars/localhost.yml` (Envoy's
broker tunnel needs an IP address, and identifiers stay out of the repo):

```sh
echo "watchman_tailnet_ip: $(tailscale ip -4 watchman)" >> ~/agent-platform/mac/ansible/host_vars/localhost.yml
```

Re-run the playbook. It makes the root key, starts the issuer daemon, waits for the first certificates, and
starts Envoy, OPA and LiteLLM in Colima (B84). If anything is still missing it says what,
and leaves the appliance stopped.

```sh
cd ~/agent-platform
uv run ansible-playbook -i mac/ansible/inventory.yml mac/ansible/site.yml --ask-become-pass
sudo tail -n 3 /var/log/agent-platform/issuer.log
```

The same address lets Prometheus watch the watchman (B102), and once the appliance is up
it scrapes Envoy, OPA and LiteLLM too (B101). Every target should say `up`:

```sh
curl -s http://127.0.0.1:9090/api/v1/targets | jq -r '.data.activeTargets[] | "\(.labels.job) \(.health)"'
```

If `watchman` is down, a Colima container cannot reach the tailnet: note it in the
reality log, because until it is fixed only the heartbeat watches the watchman.

The kill switch starts **engaged**, so no agent traffic flows until you turn it off:

```sh
cd /opt/agent-platform/lib && sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.appliance.killswitch status --file /Users/platform/appliance/state/killswitch/data.json
```

When you are ready to let agents talk to anything, turn it off (and `on` stops everything
again at once):

```sh
cd /opt/agent-platform/lib && sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.appliance.killswitch off --file /Users/platform/appliance/state/killswitch/data.json
```

Leave it engaged on setup day: [the ops agent](#18-turn-on-the-ops-agent) comes after it.

Then check that the gateway refuses what it should. This changes nothing, and every line
should say `refused` or `blocked`, with no `PROBLEM`:

```sh
~/agent-platform/scripts/gateway-test.sh
```

Things to confirm on the day, because they can only be tested on the real Mac: that the
Secure Enclave still answers the issuer after a restart, before anyone logs in, that Envoy's container user
can read the trust files through Colima's file share, and that Envoy picks up a new
certificate set within a minute (`docker logs appliance-envoy-1`).

## 15. Compare the 4-bit and 8-bit local models

The bootstrap started vllm-metal with the 4-bit model (decisions B52 to B55). The first
start downloads about 4.6 GB, so give it a few minutes. Check it answers, then score it:

```sh
curl -s http://127.0.0.1:8000/v1/models | jq '.data[].root'
cd /opt/agent-platform/lib && sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.models.compare run --label 4bit --journal /Users/platform/data/journal/journal.db
```

Switch to the 8-bit model (about 8.7 GB more to download), score it, and compare:

```sh
cd ~/agent-platform && uv run ansible-playbook -i mac/ansible/inventory.yml mac/ansible/site.yml --ask-become-pass -e local_model_variant=8bit
cd /opt/agent-platform/lib && sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.models.compare run --label 8bit --journal /Users/platform/data/journal/journal.db
```

The report prints each variant's pass rate, latency and tokens per second, case by case.
Paste it to Claude. The winner becomes the default in `mac/ansible/group_vars/all.yml`,
and the playbook is run once more without `-e` if that is the 4-bit model.

Things to confirm on the day, because they can only be tested on the real Mac: that
Metal works for a launch daemon with nobody logged in, and that containers in Colima
reach the model through `host.docker.internal:8000`.

## 16. Test a power cut

There is no UPS for now (decision B57), so practise what happens after a power cut. Do it
last, so it tests the whole stack coming back.
Pull the Mac's power cable for ten seconds, then plug it back in.

1. The Mac turns itself back on. That's `autorestart`, set by the playbook.
2. It waits at the FileVault unlock screen. Nothing runs until you type your password at
   the keyboard. Wait about seven minutes first: the watchman sends "Mac down" only after
   five minutes without a heartbeat. Planned restarts for macOS updates unlock themselves; only power cuts
   need you.
3. After the unlock, launchd starts Colima, the containers, the model and the monitoring.
   The attestation runs at boot and the heartbeat picks up its result within a minute.

Check it came back:

```sh
sudo jq '.at, .passed' /var/log/agent-platform/attest-latest.json
```

While the Mac is down, the watchman stops getting heartbeats and alerts you on Telegram
(decision B45), so a cut while you are away is not silent. The journal loses nothing it had
committed, and the execution agent must check its open orders with the broker before it
trades again.

## 17. Final checks

Everything below should be true before you call setup day done:

- `sudo jq '.passed' /var/log/agent-platform/attest-latest.json` prints `true`.
- `./scripts/oci-attest.sh` prints `All checks passed.`
- `sudo tail -n 1 /var/log/agent-platform/secrets.log` says `Delivered 4 secret file(s).`
- Telegram got the watchman's "Mac down" and recovery messages during step 16, and the
  Mac's own bot sent the step 13 urgent test (and not the digest one).
- Every Prometheus target from step 14 is `up`, and Grafana's four dashboards show data.
- Grafana opens from your phone over Tailscale.
- The kill switch status says engaged.
- `tofu plan` shows no changes in `infra/github`, `infra/tailscale` and `infra/oci`.


## 18. Turn on the ops agent

Increment 4.5. Do this only once the watchman reports that the Mac's own alerting is down
(increment 2.6). The kill switch stays engaged until item 4 below.

1. Run the playbook. It installs `platformd`, gives `ops` its files and starts its container,
   which is refused everything for now:

   ```sh
   cd ~/agent-platform && git pull && uv run ansible-playbook -i mac/ansible/inventory.yml mac/ansible/site.yml --ask-become-pass
   ```

2. Check the gateway still refuses what it should:

   ```sh
   ~/agent-platform/scripts/gateway-test.sh
   ```

3. Check `ops` is ready. This changes nothing:

   ```sh
   ~/agent-platform/scripts/ops-test.sh check
   ```

4. Turn the kill switch off. `ops` is live from here:

   ```sh
   cd /opt/agent-platform/lib && sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.appliance.killswitch off --file /Users/platform/appliance/state/killswitch/data.json
   ```

5. Run the drill. A pretend alert should make `ops` engage the kill switch and tell you why on
   Telegram, within 4 minutes. It costs a few cents of Claude:

   ```sh
   ~/agent-platform/scripts/ops-test.sh drill
   ```

6. If it passed, turn the kill switch off again with the command in item 4. In Grafana, the
   "Appliance and spend" dashboard should now show Claude spend, model requests and the digest.

## Installing updates

From here on, one command installs whatever has been merged (B220):

```sh
~/agent-platform/scripts/update-mac.sh
```

It lists what is new and asks for your Mac password, which is your yes. Press Return instead to
stop. It first tries that version in a sandpit built from nothing (B420), with the gateway test and
the chaos agent's attack, and stops with nothing changed if either fails. It then looks up this Mac's own settings, turns the kill switch on, installs, runs every check
and turns the switch off again, if it was off before (B221). It ends with `INSTALLED. Every check
passed.`

- If the sandpit itself is at fault and an install can't wait, `--without-sandpit` leaves it out.
- Add `--list` to see what is new without installing, or `--again` to repeat an install when
  nothing is new.
- If GitHub's tests are still running, type your password and leave it. It waits up to 45 minutes
  and then installs, or stops if a test fails (B415). If something else is merged in the meantime,
  GitHub may cancel those tests. It then stops, and you run it again to see the new list.
- It may wait first, because a timed job is running or due within 45 minutes. Between 01:00 and
  06:30 that can be a long wait. The flaw check and the infrastructure check only look, so it waits
  for them only while they are running (B320).
- If it says `STOPPED`, the agents stay stopped. Paste what it shows to Claude. Once the fault is
  fixed and an install has passed, turn the switch off yourself with the command in step 18, item 4.
- It doesn't apply OpenTofu plans or change the reporting database. The list says when either is
  needed.
- It also lists security updates for Homebrew's software, when the nightly check has found a serious
  flaw with a fix (B238). Your password covers those too.
- A change to the installer itself counts from the install after the one that brings it.

## The roadmap, digest and home pages

All three are on the Mac itself, so open them in Safari there:

- Home page: <http://localhost:8301>. It needs no sign-in, and links to everything else.
- Roadmap: <http://localhost:8300>. Choose its password first, once. This asks for your Mac password,
  then for the new one twice. Use 12 characters or more, and keep it in Bitwarden:

  ```sh
  ~/agent-platform/scripts/roadmap-password.sh
  ```
- Weekly digest: <http://localhost:8302>. The same password, but you sign in to it separately.

Run it again to change the password, which also signs every browser out. If the pages don't open,
the same links are in the Shared folder, in `Platform home.html`.

## If a step goes wrong

- **The playbook stops part way:** fix what it names and run it again. Every step from 5
  on is safe to re-run.
- **An OpenTofu apply fails part way:** run `tofu plan` again and read it. Never delete
  state by hand; the state bucket keeps old versions if one needs restoring.
- **The appliance misbehaves:** engage the kill switch (`killswitch on`) first, then look.
- **The journal is lost or damaged:** follow [restoring from backup](restore.md).

## What comes next

- Backups and the restore drill (playbook increment 3.1).
- Next: the first agents, behind the appliance.
