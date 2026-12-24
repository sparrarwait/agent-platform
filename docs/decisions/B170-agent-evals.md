# B170 to B174: Testing the agents, `ops` first

- **Status:** Agreed (signed off 2026-12-23)
- **Date:** 2026-12-23

## Context

B55 and B118 test a model on short, fixed questions. Nothing tested an agent: whether its queries
find the cause, whether its notes are right, and whether it touches the kill switch only when it
should. On 23 December 2026 Chris agreed to build this for `ops` now, with setup day's faults as
the first cases. The discussion behind it is in the project's eval loops note (18 December).

The first dry run of `ops` showed why it is needed. The Mac's local model wrote "nothing needs
attention" on a day with two urgent alerts, blamed unrelated log errors, and never chose the kill
switch for runaway spend.

## Decision

- **B170:** the agent's own code runs on frozen days, and both the answer and the path are marked.
- **B171:** code does the marking, never another model.
- **B172:** pull requests run the cases without a model; the Mac runs them with one every night.
- **B173:** code picks up to three real runs a week as new cases, and Chris approves them.
- **B174:** Claude is tested only on a change, for at most 25 cents a month.

### What is tested where

| | On every pull request | Every night on the Mac |
|---|---|---|
| Queries, filters and limits still show the model the cause | Yes | Yes |
| Which alerts may engage the kill switch, and in what order | Yes | Yes |
| The marking passes good answers and catches bad ones | Yes | No |
| The local model's answers | No | Yes |
| Claude's answers | No | No: inside `ops`, when something changed (B174) |

So a new prompt is only tested against the local model on the night after it is installed. To
try the cases by hand on the Mac, without recording anything, run `python -m
agent_platform.evals.ops` with `--cases`, `--config` and `--prompts` only. It then prints why
each wrong answer was wrong.

### Adding a case

Add the day to [ops-eval.yaml](../../config/ops-eval.yaml), whose first lines explain each field.
Rewrite log lines without private details first, because the repository is public. Give it one
good answer and the bad one you want caught.

### New cases from real runs

1. `ops` journals the evidence it read for each urgent alert, beside its answer.
2. Once a week the nightly job picks up to three runs and writes the pick to the journal.
3. On the Mac, `python -m agent_platform.evals.propose --journal <journal>` prints them as drafts.
4. Claude Code rewrites each draft without private details, adds the right answer and a wrong
   one, and opens one pull request for Chris.

Only urgent alerts are picked. A digest keeps its facts, but as finished text that can't be
replayed through the agent's queries.

### Not in this step

- **A held-out set.** The investment agents need cases that whoever tunes them never sees. `ops`
  has no score worth gaming, so its cases are all in the open.

## What B174 costs in time

A real alert that fires while Claude is answering a test case waits for that answer, usually
seconds and never more than five minutes. The alert itself has already gone to Telegram.

## Alternatives rejected

Each decision's row in [DECISIONS.md](../../DECISIONS.md) has its own list.

## Consequences

- The first cases were rebuilt from the reality log, not recorded, so they are only as true as
  that account. Real runs should replace them over time.
- A new measurement in `evidence.py` needs a value in the case file, or every case fails.
- Matching words can fail a good answer that uses others. The journal keeps each answer, so
  widen the list when that happens. It happened in the first run: Claude lost three cases for
  naming a log line only to say it wasn't the cause, or that it had ignored it. Such phrases are
  now under `aside`, and count as wrong only in a sentence that doesn't set them aside. Minutes
  said as the same number of hours aren't a made-up number either.
- The local model will fail some cases from the first night. That is the starting line; only a
  slip from it raises a digest alert.

## Tests

`tests/test_ops_eval.py`, and the rule tests in `mac/monitoring/rules/tests`.
