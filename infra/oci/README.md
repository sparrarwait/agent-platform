# OCI base (step 3)

Creates the platform's Oracle Cloud foundation in the London home region:

| Resource | Purpose |
|---|---|
| Compartment `agent-platform` | One boundary for policies, budgets and clean-up |
| Budget `free-tier-tripwire` ($1, actual and forecast alerts) | Any spend means something left Always Free |
| VCN, private subnet, NAT and service gateways | Outbound only; no inbound rules, no public IPs, no internet gateway |
| Default security list taken over | Removes OCI's default "SSH from anywhere" rule |
| Events rule and email topic `platform-alerts` | Oracle emails the owner when users, permissions, keys, buckets or the database change, or the database is about to stop (B305). Confirm the address from the email Oracle sends |
| Policies `mac-reads-oracles-maintenance` and `mac-reads-oracles-notices` | The Mac may see planned maintenance, announcements and the audit log, to hold work and tell the digest (B306). Reads only |
| Policy `mac-looks-at-settings` | The Mac may look at settings, never contents, so the daily check can compare them with this folder (B296) |
| Vault (DEFAULT, free) and an HSM master key | Single store of record for secrets (B5) |
| Bucket `platform-tfstate` | Private, versioned, encrypted with the master key |
| Bucket `platform-backups` | Private, encrypted; a 30-day retention rule stops past copies being overwritten or deleted. The Mac adds a copy each night (B132, [restoring](../../docs/restore.md)) |
| Bucket `platform-reporting-feed` | Private, encrypted; the Mac adds a nightly Parquet copy of the journal, the database reads it, and copies are deleted after 7 days (B112) |
| Autonomous Database `platform-reporting` (Always Free, 26ai) | One-way reporting copy of the journal for APEX, Graph and OML; ACL allows only the watchman's subnet and the platform's NAT address; mTLS required |
| Watchman instance (2 OCPU / 12 GB Arm, Ubuntu 24.04) | Tailnet member `tag:watchman`; proxies 3128 (Trading 212 only) and 3129 (reporting database only), node metrics on 9100; reads its Tailscale key from Vault |

The first apply leaves out the watchman (step 3), because it reads two secrets from the
Vault that apply creates. Between that apply and the next one, in the Tailscale admin
console (after the Tailscale policy is applied, so the tag exists) create an auth key
(**Settings → Keys → Generate auth key**: one-off, pre-approved, tag `tag:watchman`),
then store it in the Vault as a secret named `tailscale-watchman-authkey`
(**Identity & Security → Vault → platform → Secrets → Create secret**). The watchman
reads it at first boot, retrying for up to 10 minutes.

Also create a Vault secret named `telegram-alerts` holding
`{"token": "<bot token from @BotFather>", "chat_id": "<your chat id>"}`. The
heartbeat monitor on port 9101 uses it to alert you if the Mac goes quiet for 5 minutes,
fails attestation, or its journal goes backwards.

## Apply from the Mac (B96)

Applies run from your **admin account** on the Mac, never the `platform` account.
The Brewfile already installs `opentofu` and `oci-cli`. You sign in through the
browser each time, and the session it gives OpenTofu expires within an hour (it can
be extended with `oci session refresh` for up to 24 hours), so no key that can
change the whole tenancy is kept on the Mac.

**1. Sign in (each session).** A browser window opens on the Oracle sign-in page:

```sh
oci session authenticate --region uk-london-1 --profile-name agent-platform
export OCI_CLI_AUTH=security_token OCI_CLI_PROFILE=agent-platform   # for the scripts
```

OpenTofu reads the same profile: `oci_auth` defaults to `SecurityToken` and
`oci_profile` to `agent-platform`.

**2. Set the inputs.** Nothing here is committed:

```sh
cd ~/agent-platform/infra/oci
export TF_VAR_tenancy_ocid=$(awk -F= '/^\[agent-platform\]/{s=1;next} /^\[/{s=0} s&&$1=="tenancy"{print $2}' ~/.oci/config)
export TF_VAR_alert_email="you@example.com"                  # your address
read -rs TF_VAR_reporting_admin_password && export TF_VAR_reporting_admin_password
echo ${#TF_VAR_reporting_admin_password}                     # its length, to check the paste
```

The `read` line waits for the `oci-reporting-admin` password, copied from the Bitwarden app;
nothing shows as you paste. Run it on its own, then the `echo`. When you've finished,
`unset TF_VAR_reporting_admin_password`.

**3. First apply only.** The state bucket doesn't exist yet, so keep state on the
Mac's encrypted disk for this one run:

```sh
printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
tofu init
tofu plan     # read it: everything should be "create", nothing "destroy"
tofu apply -exclude=oci_core_instance.watchman   # the watchman waits for its secrets
cd ~/agent-platform && ./scripts/oci-attest.sh   # all PASS except the watchman, not built yet
./scripts/oci-state-to-bucket.sh
```

The last command creates the bucket's S3-style credential in your admin account's
`~/.aws/credentials`, copies the state across, checks it arrived and deletes the
local copy. State holds the database password, so it shouldn't stay on disk.

**Then create the secrets** (the two above, and the two in "Secrets the Mac reads"
below), and run step 4: that apply builds the watchman.

**4. Every apply after that:**

```sh
tofu init -backend-config="$HOME/.config/agent-platform/oci-backend.hcl"
tofu plan
tofu apply
cd ~/agent-platform && ./scripts/oci-attest.sh
```

## Break-glass: apply from Cloud Shell

If the Mac is down, Cloud Shell (the `>_` icon in the Oracle console) still works.
Install OpenTofu there with its checksum checked, and use a temporary API key:

```sh
V=1.13.11
ARCH=$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')
mkdir -p ~/bin && cd /tmp
curl -fsSLO "https://github.com/opentofu/opentofu/releases/download/v${V}/tofu_${V}_linux_${ARCH}.tar.gz"
curl -fsSLO "https://github.com/opentofu/opentofu/releases/download/v${V}/tofu_${V}_SHA256SUMS"
grep "tofu_${V}_linux_${ARCH}.tar.gz$" "tofu_${V}_SHA256SUMS" | sha256sum -c
tar -xzf "tofu_${V}_linux_${ARCH}.tar.gz" -C ~/bin tofu
cd ~ && git clone https://github.com/sparrarwait/agent-platform.git
oci setup config && cat ~/.oci/oci_api_key_public.pem
```

Add that public key under **Profile → My profile → Tokens and keys → Add API key**,
then export `TF_VAR_oci_auth=APIKey`, `TF_VAR_oci_profile=DEFAULT`,
`TF_VAR_tenancy_ocid="$OCI_TENANCY"`, `TF_VAR_alert_email` and
`TF_VAR_reporting_admin_password` (typed from Bitwarden on your phone), and run the
step 4 commands with `~/bin/tofu`. The state step also
needs a credential here: run `./scripts/oci-state-to-bucket.sh --credential-only`.
Delete the API key and that credential in the console when you're done.

## Secrets the Mac reads

OpenTofu creates the Mac's identity and its permission to read five named secrets,
but never the values (they would end up in state). Create each one from your admin account
after signing in (step 1). The script asks for each part, hides what you paste, checks its
shape and never puts a value in shell history or on a command line:

```sh
./scripts/new-secret.sh t212-demo-api        # the Trading 212 key and secret (Practice account)
./scripts/new-secret.sh anthropic-platform   # the Claude API key
./scripts/new-secret.sh mac-telegram-alerts  # the Mac's own alert bot: token and chat ID
./scripts/new-secret.sh tiingo-api           # share prices: a free account at tiingo.com
```

The fifth, the reporting database's read-only login, makes itself (see "The reporting
feed" below).

- **Trading 212 demo key:** create it in the Practice account under Settings → API.
  Allow-list the address from `tofu output -raw egress_ip`, and leave every
  permission that moves money off.
- **There is no live Trading 212 secret.** It gets a name and permission only when a
  strategy reaches the live tier, as its own decision.
- **Anthropic key:** create it in its own workspace at console.anthropic.com and set
  that workspace's monthly spend limit to $5 before you paste the key (B50).
- **The Mac's alert bot:** a second Telegram bot from @BotFather, not the watchman's
  (B99), so one leaked or revoked token never silences both hosts. Use the same chat ID.
- **The Mac's key pair:** the Mac makes its own and prints the public half. Paste it
  into `TF_VAR_mac_api_public_key` and re-apply, then save it to `local.auto.tfvars.json`
  as in setup step 12, or a later apply would delete it. The private key never leaves the Mac.

To rotate a secret, run the same script again with the new value, have the Mac fetch its
secrets again, then revoke the old one at its source. If the new value has an expiry date,
set it in `mac/monitoring/rules/platform.yml`: Telegram reminds you daily from 7 days before.

## Administering the watchman

The watchman has no SSH at all. It is rebuilt, not repaired: change
`watchman/cloud-init.yaml.tftpl` or the files beside it in a pull request, then from
your admin account run `tofu apply -replace=oci_core_instance.watchman`.

Once the watchman has joined the tailnet, every rebuild needs a new Tailscale key first,
because the old one worked only once: remove
the old `watchman` device in the Tailscale console, generate a key as in setup step 10, and
run `./scripts/new-secret.sh tailscale-watchman-authkey`. The key's own expiry date only
limits how long you have to use it; the watchman stays connected after that.

The new watchman restarts once at the end of its first start, to prove that everything comes back
(B311), so give it a few minutes. It then restarts itself at 23:30 UTC whenever an update needs
it, and checks its own settings nightly (B310).

The new watchman gets a new tailnet address. Put it in the Mac's settings, then run the
playbook, or Prometheus and Envoy keep using the old one:

```sh
sed -i '' "s/^watchman_tailnet_ip:.*/watchman_tailnet_ip: $(tailscale ip -4 watchman)/" ~/agent-platform/mac/ansible/host_vars/localhost.yml
```

To look inside it (break-glass), send a command through the Oracle Cloud Agent from
your admin account (or Cloud Shell). It runs as the agent's own user, is logged in OCI Audit, and needs no
inbound access:

```sh
cd ~/agent-platform && ./scripts/watchman-run.sh 'systemctl --failed; journalctl -u heartbeat -n 50'
```

## Planned: data snapshots for DuckDB (M1, proposed)

If the DuckDB plus Parquet decision (M1) is agreed, OCI's part is small and free:

- **A third bucket, `platform-snapshots`:** private, encrypted with the master key, and
  with a retention rule so a written snapshot can't be overwritten or deleted. It holds
  the I7 snapshots as Parquet files. Like `platform-backups`, it can't have versioning
  as well.
- **A separate identity for the Mac's ingest job:** it can only hold customer secret
  keys (the S3-style credential DuckDB uses), and its policy covers objects in that
  one bucket. Retention makes the files write-once, so the job can add snapshots but
  never change them. The Mac's Vault identity (B61) stays unable to hold S3 keys. The
  key goes in Vault and is fetched like any other secret (X6).
- **The Mac reads files in place** with DuckDB's `httpfs` extension against the
  bucket's S3-compatible endpoint, which goes straight to Oracle (no watchman proxy).
- **Space:** Always Free gives a Pay As You Go account 10 GB of Standard Object Storage, shared with state and
  backups. Snapshots need a size budget, and the $1 tripwire catches any overspill.
- No paid service. The OCI AI Data Platform was rejected at about £125 a month.

**Object Storage space.** Oracle now lists 10 GB of Standard storage for paid accounts, and
ours became Pay As You Go on 22 December 2026, so check the real allowance before setting
the snapshot budget. The reporting feed below shares it.

## Strategy tests on the watchman (B401)

The watchman tests new strategy questions on its spare cores. It reads the newest prices and
questions from the reporting feed and writes results to `platform-sweeps`, which the database
reads every hour. `sweeps-sync.timer` fetches and sends; `sweeps-run.timer` tests with no
network. To switch it on: apply with OpenTofu (this rebuilds the watchman, so follow the rebuild
steps above, new Tailscale key included), then `./scripts/reporting-db.sh prices` once. To see
it working: `./scripts/watchman-run.sh 'systemctl list-timers "sweeps-*"; journalctl -u sweeps-run -n 20'`.

The snapshots bucket and its identity become a new decision and a pull request when M1 is
agreed.

## The reporting feed (B111, B112, B144)

Each night at 04:15 the Mac adds a Parquet copy of the whole journal to
`platform-reporting-feed`, and an hourly job in the database loads the newest one. After the
apply that creates the bucket, and a playbook run on the Mac, set up the database once from
your admin account:

```sh
cd ~/agent-platform && ./scripts/reporting-db.sh setup
./scripts/reporting-db.sh load     # loads the newest file now and shows what is held
./scripts/reporting-db.sh reader   # makes the read-only login, or replaces its password
./scripts/reporting-db.sh views    # updates what that login may see
./scripts/reporting-db.sh prices   # adds share prices (B146) and the sweeps (B135), and does `views`
./scripts/reporting-db.sh check    # reads as that login and proves it can't do more
```

All but `check` ask for the `oci-reporting-admin` password from Bitwarden. `check` asks for
nothing: it uses the read-only login (B144), as the Mac does every 5 minutes from then on (B145). A new permission can take up
to two hours to reach the database, so if `load` is refused straight after the apply, try
again later. If the journal is ever restored from a backup and no longer matches the copy,
the load fails on purpose: empty `reporting.journal_events` and `reporting.feed_loads` as
ADMIN, then run `load` again.

The sweeps then run by themselves, a piece at a time, at the lowest priority. Their questions are
in `config/sweep-questions.yaml`: change the file, and the Mac sends the new list within an hour
of the next playbook run. The read-only login sees the answers in `reporting.sweep_answers`. If
the rules in `investment/backtest.py` change, change `sweeps.sql` to match, paste in the new answers
from `python -m agent_platform.investment.backtest`, and run `prices` again.

## Things to confirm on the first apply

Confirmed on 22 December 2026: the access list works on the free tier (it refuses with a 403
that says "IP Address Rejected", so an answer alone doesn't prove a way in), the dynamic group was created, state locking works, and the
Mac's fetch by name works. Still open, or useful for a rebuild:

- If the watchman fails with "Out of host capacity", set `TF_VAR_watchman_ad_index=2` and re-apply. The
  free Arm allowance is in availability domains 1 and 3 (indexes 0 and 2); domain 2 has none.
- Which OML features the free tier allows. The investment thread will run a small
  test once data is flowing.
- The retention rule is created **unlocked**. Locking is permanent (not even Oracle
  Support can undo it), so it's a separate decision once backups have run cleanly.

## Tests

- On every pull request: `tofu validate`, Trivy misconfiguration scan, and
  `tests/test_oci_network.py` (no ingress rules, no internet gateway, no public IPs,
  private encrypted buckets that keep history, free vault type, reporting database
  on the free tier with an ACL and mTLS).
- After every apply: `scripts/oci-attest.sh` checks the live tenancy.
