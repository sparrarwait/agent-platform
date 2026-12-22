# B134 to B140: Keeping the free databases busy

- **Status:** Agreed (signed off 2026-12-22)
- **Date:** 2026-12-22

## Context

On 22 December 2026 Chris asked for the free Oracle databases to work hard all day, every
day, by the end of the month, and for the optimisation plan (B106 to B108) to account for
it. Offered real strategy testing, only the agreed step 3.3, or made-up load, Chris chose
real strategy testing. That lifts the build freeze for the work in this note and nothing
else.

Facts, checked 22 December 2026:

- Each free database has 1 CPU and 20 GB, fixed. A tenancy may have two; we have one.
  ([Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm))
- Oracle's pages disagree on simultaneous sessions (20 or 30), so we plan for 20.
- A free database stops after 7 idle days. Connecting and running SQL resets the clock.
  ([Always Free database](https://docs.oracle.com/iaas/autonomous-database-shared/doc/autonomous-always-free.html))
  `platform-reporting` is due to stop at 13:37 on 29 December 2026.
- Oracle doesn't say whether jobs running inside the database count as activity.
- Monitoring is too light to fill a CPU. Sweeps can, because there is always another
  variant or period to try.

## Decision

- **B134:** each database that holds data averages at least 80% CPU over a full day, and
  only work with a saved result counts.
- **B135:** large sweeps run first inside the database, at the lowest priority, over a
  copy of the price history. The second free database follows once the first has met the
  target for three days.
- **B136:** Oracle's free metrics exporter runs on the watchman with its own read-only
  login, and its connections also keep the database awake.
- **B145 (replaces B136, same day):** the Mac reads CPU and storage itself, through the
  read-only login B144 added, so the exporter isn't needed.
- **B137:** every variant is counted, and a result must beat luck before it goes
  into paper trading.
- **B147:** the exact rules, costs, score and shuffle the sweeps use, with the starting rules
  taken from the investment reference.
- **B138:** every sweep answers a listed question that names what it could change.
- **B139:** evidence, not approval, decides what happens in paper trading. Real money is
  outside it.
- **B140:** live trading comes to follow the same logic once paper trading is proven,
  behind a gate only Chris opens. Infrastructure changes always need Chris's approval.

### How a result is used

1. The `research` agent picks the next question. Until it is live, Claude Code does.
2. A sweep tests variants of the mechanical rules against that question.
3. A variant that passes the luck check starts as a paper portfolio by itself.
4. After at least three months, a variant that passes B139's test replaces the current
   paper rules. The journal and the digest say what changed and why.
5. The investment agents choose from the shortlist those rules produce (B90). Their own
   choices are never tested on past data, because the models may remember it (B91).

Paper trading arrives with step 6c, after the wave 5 review. Until then the sweeps settle
the starting rules for 6c and the baseline the agents have to beat in 6d.

### Order of work

1. Before 13:37 on 29 December: one sign-in and one query, to reset the idle clock.
2. Step 3.3 as already agreed (B35, B111). B112 covers the bucket and its identities.
3. Monitoring: CPU and storage in Grafana, and its alert (B145, which replaced B136).
4. Price history: the Mac fetches free daily US prices (B146) and sends them by the same
   route. Only this part of step 6b moves forward.
5. The matching check against the Python backtest, then sweeps (B135, B137, B138).
6. The second database.

Steps 1 to 5 are the aim for 31 December. The second database probably falls in January.

### What the first tests can't tell us

- Prices are in dollars. The pound's moves against the dollar are left out.
- A share that stops trading is sold at its last price. One that failed may have been worth
  less, so the results are a little kind to shares that end badly.
- Market size and sector limits aren't tested, because the free prices don't include them.
- The starting list has about 3,900 variants, 390,000 tests with the shuffles. On a test machine that is
  roughly half a day's work for one CPU, repeated every four weeks when prices are refreshed. Keeping
  the database at 80% needs new questions all the time.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Made-up load | Meets the number and teaches nothing |
| Only step 3.3 | Keeps the database awake but mostly idle |
| Sweeps on the watchman only | Leaves the database's CPU unused |
| Grafana's Oracle plugin | [Needs a paid plan](https://grafana.com/docs/plugins/grafana-oracle-datasource/latest/install/) |
| Chris approving each candidate | Slow; paper trading can be undone, so evidence can decide (B139) |
| Database Management | Free-tier support and cost not confirmed |

## Consequences

- The mechanical rules exist twice, in Python and in the database. The matching check is
  what keeps them the same.
- The Mac holds a read-only database login, in memory only (B144). The watchman is unchanged.
- The database holds price history as well as the journal copy. It still never writes
  back to the Mac.
- Revisit if lowest-priority jobs can't fill the CPU on their own, if reports slow down
  while sweeps run, or if Oracle changes the free tier.

## To test while building

- The free database can read the bucket with its resource principal, so no password is
  stored in it.
- Whether `DBMS_PERF`, the package behind Performance Hub's report, works on the free tier.
- How much Object Storage is free. The repository assumes 20 GB, but Oracle now lists
  10 GB of Standard storage for paid accounts, and ours became Pay As You Go on
  22 December.

## Tests

Each decision's `review` entry in [enforcement.yaml](enforcement.yaml) names the tests to
add as it is built.
