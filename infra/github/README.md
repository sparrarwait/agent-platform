# GitHub repository as code

Manages this repository's own settings with OpenTofu: visibility, merge options,
secret scanning and push protection, Dependabot security updates, and the
`protect-main` ruleset. Changing a setting means changing this code in a pull
request, not clicking in the web UI.

## What must pass before a merge

`required_checks` in `variables.tf` names every job that runs on a pull request (B246). Add a job's
name here in the pull request that adds the job; a test compares the two. Apply it only after that
pull request has merged, or every other one will wait for a check that doesn't exist yet.

## Apply (from your own machine)

```sh
cd infra/github
export GITHUB_TOKEN="$(gh auth token)"   # needs admin on the repo
tofu init -backend-config="$HOME/.config/agent-platform/oci-backend.hcl"
tofu plan     # read it: the first plan imports 3 resources and changes a few settings
tofu apply
```

The first apply adopts the settings made by hand on 6 Dec 2026 (see `imports.tf`),
then makes these changes on top:

- turns on secret scanning, push protection and Dependabot security updates
- allows squash merges only, and deletes merged branches automatically
- turns off the unused Projects tab

## State

State is in the private, versioned `platform-tfstate` bucket (B133), under
`github/terraform.tfstate`. The endpoint file and the credential are the ones
`scripts/oci-state-to-bucket.sh` made for `infra/oci`.

## Drift

If someone changes a setting in the web UI, `tofu plan` shows it as a change to
undo. CI checks formatting and validity on every pull request; it does not apply.

## Provider lock file

The first `tofu init` writes `.terraform.lock.hcl`, which pins the provider's
checksums. Add hashes for both machines, then commit it in a pull request:

```sh
tofu providers lock -platform=darwin_arm64 -platform=linux_amd64
```
