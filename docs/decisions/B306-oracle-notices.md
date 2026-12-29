# B306: The Mac reads Oracle's notices, and work holds for planned downtime

- **Status:** Agreed
- **Date:** 2026-12-29

## Context

Oracle announces maintenance and reports what changes. The owner wants planned downtime handled
without being told about it, and asked about streaming. Checked 29 December 2026:

- OCI Streaming [isn't in the free tier](https://www.oracle.com/cloud/streaming/faq/).
- An Events rule sends to Notifications, Streaming or Functions, not to a bucket.
- A machine that can't be moved live for maintenance is
  [dated 14 to 16 days ahead](https://docs.oracle.com/en-us/iaas/Content/Compute/References/infrastructure-maintenance.htm),
  and the date can be read through the API.
- The database [stays up during its maintenance](https://docs.oracle.com/en/cloud/paas/autonomous-database/serverless/adbsb/maintenance-windows-patching.html),
  though connections may drop. The window is in its `DB_NOTIFICATIONS` view.

## Decision

A job on the Mac reads Oracle's notices every hour and keeps a maintenance calendar. No stream.

**What it reads.** Planned machine maintenance, database maintenance, Oracle's announcements and
the audit log's entries since its last look. Code sorts them. The ops agent puts what matters in the
daily digest, and nothing goes to Telegram unless a hold stops something urgent.

**The calendar.** Each entry has a start, an end, what is affected (watchman or database) and where
it came from. It sits beside the trading calendar (B121). The owner can add an entry by hand.

**Holding.** Each job names what it needs. In a window:

| Affected | What waits | What carries on |
|---|---|---|
| Watchman | Anything that goes to Trading 212, so no orders; the copy to the database | The Mac's journal and local work |
| Database | The nightly load and the hourly check | The Mac's journal. The copy catches up, as each one is whole |

Nothing is cached to get round a window. Orders are never queued to be sent later, because the price
they were decided on would be old. Alerts that the window itself would set off are silenced for its
length, and fire as usual if the thing isn't back when it ends.

**Email** stays for what can't wait for the Mac (B305).

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| OCI Streaming | Paid, one more service to run, and it keeps at most 7 days |
| Events to a bucket through Functions | Code to run and patch in Oracle for notices the Mac can ask for |
| A stream on the Mac for logs | They already flow into Loki (B8). What is missing is reading them often (B152) |
| Caching to keep trading through a window | An order decided on old data is worse than no order |

## Consequences

The Mac learns of a notice up to an hour late, or when it is next on. Reading the audit log,
announcements and maintenance needs more read-only permission for the Mac, which the owner approves
as its own plan. The database view may need the owner to grant it once. Until this is built, Oracle's
critical database notices, failed logins among them, reach nobody.

## Tests

When built: a window holds the jobs that name what it affects and no others; an unreadable calendar
holds trading; the new permissions are read-only.
