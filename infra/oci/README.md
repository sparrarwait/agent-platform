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

Before the first apply, in the Tailscale admin console create an auth key
(**Settings → Keys → Generate auth key**: one-off, pre-approved, tag `tag:watchman`),
then store it in the Vault as a secret named `tailscale-watchman-authkey`
(**Identity & Security → Vault → platform → Secrets → Create secret**). The watchman
reads it once at first boot.

Also create a Vault secret named `telegram-alerts` holding
`{"token": "<bot token from @BotFather>", "chat_id": "<your chat id>"}`. The
heartbeat monitor on port 9101 uses it to alert you if the Mac goes quiet for 5 minutes,
fails attestation, or its journal goes backwards.

## Apply from OCI Cloud Shell

Cloud Shell is the terminal inside the Oracle console (the `>_` icon at the top
right). Nothing secret leaves Oracle, and nothing is installed on your own machine.

**1. Install OpenTofu in Cloud Shell (once).** Checks the download before using it.

```sh
V=1.13.11
ARCH=$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')
mkdir -p ~/bin && cd /tmp
curl -fsSLO "https://github.com/opentofu/opentofu/releases/download/v${V}/tofu_${V}_linux_${ARCH}.tar.gz"
curl -fsSLO "https://github.com/opentofu/opentofu/releases/download/v${V}/tofu_${V}_SHA256SUMS"
grep "tofu_${V}_linux_${ARCH}.tar.gz$" "tofu_${V}_SHA256SUMS" | sha256sum -c
tar -xzf "tofu_${V}_linux_${ARCH}.tar.gz" -C ~/bin tofu
~/bin/tofu version
```

**2. Get the code.**

```sh
cd ~ && git clone https://github.com/sparrarwait/agent-platform.git
cd ~/agent-platform/infra/oci
```

**3. Give OpenTofu a way to sign in.** Cloud Shell's own sign-in works for the
`oci` command but isn't guaranteed to work for OpenTofu. The reliable route is an
API key created inside Cloud Shell, so the private key never leaves Oracle:

```sh
oci setup config        # accept the defaults; paste your user OCID and tenancy OCID when asked
cat ~/.oci/oci_api_key_public.pem
```

Then in the console: **Profile (top right) → My profile → Tokens and keys → Add API key
→ Paste a public key**, paste it, and click **Add**. Delete this key once state has
moved to the bucket and the watchman can apply future changes itself.

**4. Plan and apply.**

```sh
export TF_VAR_tenancy_ocid="$OCI_TENANCY"     # if empty, use the tenancy OCID from step 3
export TF_VAR_alert_email="you@example.com"   # your address; never committed
export TF_VAR_reporting_admin_password='...'  # 12-30 chars, generated in Bitwarden
~/bin/tofu init
~/bin/tofu plan     # read it: everything should be "create", nothing "destroy"
~/bin/tofu apply
```

**5. Check the door is shut.**

```sh
cd ~/agent-platform && ./scripts/oci-attest.sh
```

Every line should say PASS. Then move state into the bucket (next PR adds the
backend configuration and the one command to migrate).

## Administering the watchman

The watchman has no SSH at all. It is rebuilt, not repaired: change
`watchman/cloud-init.yaml.tftpl` or the files beside it in a pull request, then in
Cloud Shell run `~/bin/tofu apply -replace=oci_core_instance.watchman`.

To look inside it (break-glass), send a command through the Oracle Cloud Agent from
Cloud Shell. It runs as the agent's own user, is logged in OCI Audit, and needs no
inbound access:

```sh
cd ~/agent-platform && ./scripts/watchman-run.sh 'systemctl --failed; journalctl -u heartbeat -n 50'
```

## Things to confirm on the first apply

- The reporting database's access list accepts the NAT address on the free tier
  (Oracle's docs describe ACLs for Autonomous Database generally, not Always Free
  specifically).
- If the watchman fails with "Out of host capacity", set `TF_VAR_watchman_ad_index=1` (or 2) and re-apply.
- Dynamic groups: newer tenancies use identity domains; if the dynamic group fails to create, it moves to the Default domain in a follow-up.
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
