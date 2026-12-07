# Mac mini setup day

Copy and paste, top to bottom. Budget about two hours, most of it waiting for downloads.
Every step after step 5 is safe to re-run.

You need: the Mac on Wi-Fi, a keyboard and screen for the first hour, Bitwarden open on
your phone or laptop, and a laptop on the same Wi-Fi for step 9.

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

## 4. Turn on Remote Login (SSH) for your account only

System Settings > General > Sharing > Remote Login: On. Click the (i) and set
"Allow access for" to **Only these users**: your admin account.

(Apple requires this to be switched on by hand. The playbook then hardens it: keys only,
no root, no forwarding.)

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

## 6. Add your laptop's SSH key

Password login over SSH is off, so add your laptop's public key before you walk away.
On the laptop:

```sh
ssh-keygen -t ed25519 -C "laptop to mac mini"
```

Then on the Mac, paste the laptop's `~/.ssh/id_ed25519.pub` line into
`~/.ssh/authorized_keys`:

```sh
mkdir -p ~/.ssh && chmod 700 ~/.ssh && nano ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
```

If the laptop is a Mac on macOS 26 or later, a Secure Enclave key is better, because it
cannot be copied off the laptop:

```sh
sc_auth create-ctk-identity -l ssh -k p-256-ne -t bio
ssh-keygen -w /usr/lib/ssh-keychain.dylib -K -N ""
```

## 7. Prove the attestation catches drift

This is increment 1's "done when". Turn the firewall off, check it is reported, turn it back on:

```sh
sudo /usr/libexec/ApplicationFirewall/socketfilterfw --setglobalstate off
(cd /opt/agent-platform/lib && sudo /opt/homebrew/bin/python3.12 -E -s -m agent_platform.host.attest) ; echo "exit code $?"
sudo /usr/libexec/ApplicationFirewall/socketfilterfw --setglobalstate on
```

Expect `FAIL  Firewall is on` and a non-zero exit code, then a clean run after.

## 8. Apply the GitHub repository settings

Secret scanning, push protection and Dependabot security updates are still off on the live
repo, because [infra/github](../infra/github) has never been applied (decision B22).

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

Read the plan before typing `yes`: it should only change repository settings. Then commit
`infra/github/.terraform.lock.hcl` on a branch and open a pull request.

## 9. Test a restart (the FileVault trade-off)

FileVault locks the disk at every cold start, so after a **power cut** the Mac waits at
the unlock screen and no agents run until it is unlocked (decision B28). Planned restarts
for macOS updates unlock themselves.

Since macOS 26 you can unlock it over SSH from another computer **on the home network**
(macOS 26.5 or later for Wi-Fi). Tailscale does not run until after the unlock, so this
only works at home. Test it now, from your laptop on the same Wi-Fi:

```sh
sudo shutdown -r now        # on the Mac
ssh <admin>@<mac-name>.local  # from the laptop, about a minute later; enter your password to unlock
```

If this does not work over Wi-Fi, tell Claude: the fallback is a keyboard and screen, and
a small UPS makes power cuts rare.

## 10. Monitoring over Tailscale

The bootstrap already started node metrics, the heartbeat and the Prometheus, Loki and
Grafana stack. They all listen on 127.0.0.1 only. Once the Mac has joined Tailscale
([infra/tailscale/README.md](../infra/tailscale/README.md)), publish just two of them to
the tailnet. The policy lets only you reach Grafana, and only the watchman reach metrics.

```sh
sudo tailscale serve --bg --tcp=3000 tcp://localhost:3000   # Grafana, for you
sudo tailscale serve --bg --tcp=9100 tcp://localhost:9100   # Mac metrics, for the watchman
sudo cat /Users/platform/monitoring/secrets/grafana_admin_password
```

Open `http://<mac-name>:3000` on your laptop or phone and sign in as `admin` with that
password. Save it in Bitwarden.

Check that the heartbeat would send what you expect:

```sh
cd /opt/agent-platform/lib && sudo -u platform /opt/homebrew/bin/python3.12 -E -s -m agent_platform.host.heartbeat --url http://watchman:9101/heartbeat --dry-run
```

## 11. Create the root of trust

The platform's root key lives in the Mac's Secure Enclave and can never be copied off it
(decisions B6, B46). Build the helper and create the key once:

```sh
sudo mkdir -p /opt/agent-platform/bin /opt/agent-platform/identity
sudo swiftc -O ~/agent-platform/mac/identity/se-sign.swift -o /opt/agent-platform/bin/se-sign
sudo /opt/agent-platform/bin/se-sign create --key /opt/agent-platform/identity/root.key
```

It prints the root public key. Paste it to Claude: it goes in the repo as the pinned
trust anchor (a public key is safe to publish). If the Mac is ever replaced, a new root is
created the same way and the pinned key is changed in a pull request.

## 12. Compare the 4-bit and 8-bit local models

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

## What comes next

- Increment 2: apply the Tailscale policy, then join the Mac with `tag:mac`
  ([infra/tailscale/README.md](../infra/tailscale/README.md)).
- Next: secrets (Vault from the Keychain), then deploying the appliance with its daily certificates.
