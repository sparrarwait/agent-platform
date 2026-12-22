# OCI base (step 3)

Creates the platform's Oracle Cloud foundation in the London home region:

| Resource | Purpose |
|---|---|
| Compartment `agent-platform` | One boundary for policies, budgets and clean-up |
| Budget `free-tier-tripwire` ($1, actual and forecast alerts) | Any spend means something left Always Free |
| VCN, private subnet, NAT and service gateways | Outbound only; no inbound rules, no public IPs, no internet gateway |
| Default security list taken over | Removes OCI's default "SSH from anywhere" rule |
| Vault (DEFAULT, free) and an HSM master key | Single store of record for secrets (B5) |
| Bucket `platform-tfstate` | Private, versioned, encrypted with the master key |
| Bucket `platform-backups` | Private, encrypted; a 30-day retention rule stops past copies being overwritten or deleted |
| Autonomous Database `platform-reporting` (Always Free, 26ai) | One-way reporting copy of the journal for APEX, Graph and OML; ACL allows only the platform's NAT address; mTLS required |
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

OpenTofu creates the Mac's identity and its permission to read three named secrets,
but never the values (they would end up in state). Create each one once from your
admin account after signing in (step 1). The value is read from the keyboard, so it
never lands in shell history:

```sh
comp=$(tofu -chdir=infra/oci output -raw compartment_id)
vault=$(tofu -chdir=infra/oci output -raw vault_id)
key=$(oci kms management key list --compartment-id "$comp" \
  --service-endpoint "$(oci kms management vault get --vault-id "$vault" --query 'data."management-endpoint"' --raw-output)" \
  --query "data[?\"display-name\"=='platform-master'].id | [0]" --raw-output)

new_secret() {  # name, then paste the value and press Ctrl-D
  oci vault secret create-base64 --compartment-id "$comp" --vault-id "$vault" --key-id "$key" \
    --secret-name "$1" --secret-content-content "$(base64 | tr -d '\n')" >/dev/null && echo "created $1"
}
new_secret t212-demo-api        # {"api_key":"...","api_secret":"..."} from Trading 212 (Practice account)
new_secret anthropic-platform   # the Claude API key
new_secret mac-telegram-alerts  # {"token":"...","chat_id":"..."} for the Mac's own alert bot
```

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
  into `TF_VAR_mac_api_public_key` and re-apply. The private key never leaves the Mac.

To rotate a secret, run `oci vault secret update-base64 --secret-id ... --secret-content-content "$(base64 | tr -d '\n')"`
and revoke the old value at its source.

## Administering the watchman

The watchman has no SSH at all. It is rebuilt, not repaired: change
`watchman/cloud-init.yaml.tftpl` or the files beside it in a pull request, then from
your admin account run `tofu apply -replace=oci_core_instance.watchman`.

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
- **Space:** Always Free gives 20 GB of Object Storage in total, shared with state and
  backups. Snapshots need a size budget, and the $1 tripwire catches any overspill.
- No paid service. The OCI AI Data Platform was rejected at about £125 a month.

**The reporting database's nightly feed (B35, refined by B111).**
The Autonomous Database loads its reporting copy from Parquet in Object Storage,
not from a direct push. That Parquet goes in a **separate bucket,
`platform-reporting-feed`**, not in `platform-snapshots`:

- The feed is rebuilt every night, so it has to be overwritten. A retention rule
  applies to the whole bucket, so a write-once bucket can't hold it, and keeping
  every night's copy would fill the 20 GB.
- The bucket is private and encrypted, with a lifecycle rule that deletes objects
  after 7 days. That keeps a week to reload from and caps its share of the space at
  about seven nightly copies.
- The Mac's ingest identity may write to it. The database reads it with its
  **resource principal**: a dynamic group matching only the reporting database, and
  a policy that lets it read objects in that bucket and nothing else. No password or
  key is stored in the database. Resource principal on the Always Free tier goes on
  the first-apply check list.
- Space: state and the backups' 30 days take very little. Snapshots and the feed
  share what's left, so the snapshot size budget is set with the feed in mind.

B110 also runs large parameter sweeps on OCI Always Free compute. Before that is
built, B112 also has to say how sweep code reaches the watchman (it has no SSH and is
rebuilt from cloud-init, so the code would come from a pinned, hash-checked bundle in
Object Storage), which unprivileged user runs it at the lowest priority with B108's
reserved slice, and the one policy that lets the watchman write results to the
snapshots bucket and nothing else.

Both buckets and their identities become one new OCI decision (B112, the next
number) and a pull request when M1 is agreed.

## Things to confirm on the first apply

- The reporting database's access list accepts the NAT address on the free tier
  (Oracle's docs describe ACLs for Autonomous Database generally, not Always Free
  specifically).
- If the watchman fails with "Out of host capacity", set `TF_VAR_watchman_ad_index=1` (or 2) and re-apply.
- Dynamic groups: newer tenancies use identity domains; if the dynamic group fails to create, it moves to the Default domain in a follow-up.
- Which OML features the free tier allows. The investment thread will run a small
  test once data is flowing.
- The state lock: if `oci-state-to-bucket.sh` fails on the lock file, Object Storage's
  S3 API isn't honouring conditional writes. Set `use_lockfile = false` in
  `backend.tf` (only one person applies).
- The Mac's user: in tenancies with identity domains, creating a user through this
  API may insist on an email address. If so, it moves to the Default domain in a
  follow-up.
- The Mac's first secret fetch: Oracle maps fetching a secret by name to the same
  permission as fetching it by ID, which the policy grants. If the fetch still
  returns 404, the policy needs one more line scoped to the same two names.
- The retention rule is created **unlocked**. Locking is permanent (not even Oracle
  Support can undo it), so it's a separate decision once backups have run cleanly.

## Tests

- On every pull request: `tofu validate`, Trivy misconfiguration scan, and
  `tests/test_oci_network.py` (no ingress rules, no internet gateway, no public IPs,
  private encrypted buckets that keep history, free vault type, reporting database
  on the free tier with an ACL and mTLS).
- After every apply: `scripts/oci-attest.sh` checks the live tenancy.
