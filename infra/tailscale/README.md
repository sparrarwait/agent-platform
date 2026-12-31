# Tailscale policy as code

The tailnet's access policy lives in [policy.hujson](policy.hujson) and is applied with
OpenTofu. Everything is denied unless a grant below allows it (decision B4).

| From | To | Ports | Why |
|---|---|---|---|
| Chris's devices (`autogroup:admin`) | Mac (`tag:mac`) | 3000 | Grafana from his phone |
| Chris's devices | Mac | 443 | the one sign-in, over HTTPS (B365) |
| Chris's devices | Watchman (`tag:watchman`) | 3129 | browser proxy to APEX on the reporting database (B178 on the Mac) |
| Mac | Watchman | 9101 | heartbeat to the dead-man's switch |
| Mac | Watchman | 3128 | broker egress proxy: Trading 212 only, execution agent only (B32) |
| Mac | Watchman | 3129 | reporting egress proxy: reading the load and the database's use (B144, B145) |
| Mac | Watchman | 9100, ping | the Mac watches OCI |
| Watchman | Mac | 9100, ping | OCI watches the Mac |

Nothing can reach Chris's own devices, and nothing can SSH to either server: Chris uses
the Mac's own keyboard and screen with Remote Login off (B56), and the watchman has sshd
disabled and is rebuilt from cloud-init, with OCI Run Command for emergencies (B58).

## Tests, twice

- **In CI, offline:** `tests/test_tailscale_policy.py` evaluates the grants and checks them
  against an exact expected matrix, so any new access shows up as a failing test that has
  to be changed on purpose. It also bans wildcards and grants towards people's devices.
- **At plan time, by Tailscale:** the `tests` section in the policy runs on Tailscale's
  servers during `tofu plan`. A failing test stops the apply. Tailscale's tests don't accept
  an autogroup as the source, so the test for Chris's devices uses the login in
  `TF_VAR_admin_login`, which stays out of the repo (B34).

## Apply (from the Mac, after setup day)

1. In the Tailscale admin console, open **Settings > Trust credentials** and create an
   OAuth client with only the **Policy File: write** scope. Save the secret in Bitwarden.
2. Run:

```sh
cd ~/agent-platform/infra/tailscale
read -rs TAILSCALE_OAUTH_CLIENT_SECRET && export TAILSCALE_OAUTH_CLIENT_SECRET
export TAILSCALE_OAUTH_CLIENT_ID=<client id>
export TF_VAR_admin_login=<your login>   # as shown on the console's Users page
tofu init -backend-config="$HOME/.config/agent-platform/oci-backend.hcl"
tofu plan     # Tailscale runs the policy tests here
tofu apply
unset TAILSCALE_OAUTH_CLIENT_SECRET TAILSCALE_OAUTH_CLIENT_ID TF_VAR_admin_login
```

`.terraform.lock.hcl` pins the provider. After changing its version, run `tofu providers
lock -platform=darwin_arm64 -platform=linux_amd64` and commit the file in a pull request.

State is in the private, versioned `platform-tfstate` bucket (B133), under
`tailscale/terraform.tfstate`.

The first apply replaces Tailscale's default allow-all policy, so do it before tagging
any device.

## Joining devices

```sh
# Mac mini (once, after the policy is applied)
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

Tagged devices do not expire, and belong to the tailnet rather than to a person.
The watchman joins with `tag:watchman` from its cloud-init (OCI thread). Your phone joins
as you, with the normal Tailscale app, for Grafana and alerts away from home.

## Later

Applying from CI with GitHub's OIDC token (Tailscale's federated identity) would remove
the stored OAuth secret altogether. It is a good fit for the crypto-bound identity work,
so it is noted for increment 6 rather than done now.
