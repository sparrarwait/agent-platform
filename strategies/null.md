---
name: Do nothing
status: testing
since: 2026-12-23
scenarios: []
changes: [B128, B129, B130, B131]
---
Deliberately buys and sells nothing. It is there to prove everything around a decision first:
connecting to the Trading 212 practice account, checking that our records match theirs, and
keeping a record of every run.
It needs seven days of clean checks with no mismatch among them before any strategy is allowed to
trade, even with pretend money.
