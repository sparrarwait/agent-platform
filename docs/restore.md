# Restoring from backup

What the platform keeps off the Mac, and how to get it back (decision B132).

| What | Where in the `platform-backups` bucket | How often |
|---|---|---|
| The journal | `journal/YYYY/MM/DD/<time>-seq<last event>.db.gz` | 03:30 every night, and at every restart |
| Settings files that are in no repository, the roadmap (`roadmap.json`), the digest ratings (`ratings.json`) and your marks on the learning questions (`question-marks.json`) | `settings/YYYY/MM/DD/<time>/` | with each journal copy |
| The price history, earlier versions of changed prices included | `prices/<time>.tar` | weekly |

OpenTofu state for all three roots is in the versioned `platform-tfstate` bucket (B60,
B133). Everything else is rebuilt: code and configuration from this repository, secrets
from Vault or Bitwarden, model weights by downloading them again. The root key can't be
backed up, because it never leaves the Mac's Secure Enclave; a new Mac makes a new one
(setup step 14).

A copy can't be overwritten or deleted for 30 days, by anyone. Oracle deletes it once it is
90 days old (B413). If backups ever stop, restore or take the newest copies out of the bucket
before then.

## The restore drill

Run it from the admin account, not the platform account, so that it proves a restore needs
nothing the platform account holds. It touches no live file.

```sh
cd ~/agent-platform
oci session authenticate --region uk-london-1 --profile-name agent-platform
PYTHONPATH=src python3.12 -m agent_platform.backup.nightly \
  --profile agent-platform --auth security_token \
  restore --out "$(mktemp -d)/journal.db"
```

It passes when it prints `PASS  restored journal/...` with the number of events and the
last event's hash. To restore an older copy, add `--name` and its full name; to see them all:

```sh
oci os object list --bucket-name platform-backups --prefix journal/ --all \
  --profile agent-platform --auth security_token --query 'data[].name'
```

Then prove that Oracle refuses to delete or overwrite a backup. The script tries on a test
file of its own, never on a real copy:

```sh
export OCI_CLI_AUTH=security_token OCI_CLI_PROFILE=agent-platform
./scripts/oci-retention-test.sh
```

Run both every three months, and after any change to the journal, the backup code or the
bucket.

## Putting the price history back

```sh
oci os object list --bucket-name platform-backups --prefix prices/ --all \
  --profile agent-platform --auth security_token --query 'data[].name'
oci os object get --bucket-name platform-backups --name prices/<time>.tar --file prices.tar \
  --profile agent-platform --auth security_token
```

Unpack it into `/Users/platform/data/marketdata/`, owned by `platform`. The price job then
fetches only what is missing.

## Putting a restored journal back

1. Engage the kill switch, and stop anything that writes to the journal.
2. Find out why the live journal was lost before replacing it. Keep the old file: move it
   aside, along with `journal.db-wal` and `journal.db-shm`.
3. Restore as in the drill, then copy the file to `/Users/platform/data/journal/journal.db`,
   owned by `platform` with mode 0600.
4. Events written after the last copy are gone. Before any agent trades again, compare the
   broker's own order history with the journal: reconciliation (B130) halts on a difference.
5. The watchman reports that the journal went backwards. That is expected once.

## When the backup says the journal no longer contains an event

The job compares the live journal with the newest copy before it uploads anything. This
message means the live file was replaced, cut short or rewritten since that copy. Engage the
kill switch, restore the newest copy beside the live file and compare them.

If the journal was put back from an older copy on purpose, the newest copy in the bucket is
ahead of it, so the check goes on failing. There is no override: changing that is a reviewed
code change.
