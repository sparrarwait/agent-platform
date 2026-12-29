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
  though connections may drop. The window is shown with the database's settings.

## Decision

A job on the Mac reads Oracle's notices every hour and keeps a maintenance calendar. No stream.

**What it reads.** Planned machine maintenance, database maintenance, Oracle's announcements and
the audit log's changes since its last look (who did what, not what was looked at). Code sorts them. The ops agent puts what matters in the
daily digest, and nothing goes to Telegram unless a hold stops something urgent.

**The calendar.** Each entry has a start, an end, what is affected (watchman or database) and where
it came from. It sits beside the trading calendar (B121). The owner can add an entry by hand in
`config/maintenance.yaml`. No entry lasts more than a day, so a wrong date can't stop work for long.
Announcements go to the digest only and hold nothing.

**Holding.** Each job names what it needs. In a window:

| Affected | What waits | What carries on |
|---|---|---|
| Watchman | The daily Trading 212 check, practice orders, the database check and the paper portfolios | The Mac's journal and local work, and the nightly copy to Oracle's storage |
| Database | The database check and the paper portfolios | The Mac's journal. The copy catches up, as each one is whole |

Nothing is cached to get round a window. Orders are never queued to be sent later, because the price
they were decided on would be old. The "watchman silent" alert stays quiet during a watchman window,
and fires as usual if the watchman isn't back when it ends.

**Email** stays for what can't wait for the Mac (B305).

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| OCI Streaming | Paid, one more service to run, and it keeps at most 7 days |
| Events to a bucket through Functions | Code to run and patch in Oracle for notices the Mac can ask for |
| A stream on the Mac for logs | They already flow into Loki (B8). What is missing is reading them often (B152) |
| Caching to keep trading through a window | An order decided on old data is worse than no order |

## Consequences

The Mac learns of a notice up to an hour late, or when it is next on. It needs more read-only
permission: maintenance on the platform's machine, and, across the whole tenancy, announcements and
the audit log. The owner approves that as its own plan, and until then those parts say they can't be
read. Database maintenance needs nothing new. An unreadable calendar holds trading, so a fault here
can stop the daily check, which the digest shows. Oracle's critical database notices, failed logins
among them, still reach nobody.

## Tests

`tests/test_notices.py`: a window holds the jobs that name what it affects and no others, no window
lasts over a day, an unreadable calendar holds trading, a source that fails keeps its windows, and
the new permissions only read. `mac/monitoring/rules/tests` covers the quiet alert. Written from
Oracle's documentation and command line, and not yet run against the account.
