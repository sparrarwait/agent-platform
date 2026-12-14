# B121 to B123: Agents run in trading-day windows

- **Status:** Agreed (signed off 2026-12-14)
- **Date:** 2026-12-14

## Context

On 14 Dec 2026 Chris asked for time to be optimised: trading agents should only be alive
when they have work, with windows worked out from the UK and US opening and closing
times, UK and US holidays pulled into a calendar, and the optimiser giving a view on when
best to run each new agent as more are deployed.

Facts that shape it (checked 14 Dec 2026):

- **The data is end of day.** Free end-of-day prices (B94) and a daily cadence for live
  and paper portfolios (B106) mean agents decide on the previous close, not on live
  prices. So trading hours are the *light* part of the day: orders go in, fills come
  back. The thinking happens after the close, and the heavy batch work overnight.
- **Two markets, two clocks.** The London Stock Exchange (calendar `XLON`) trades 08:00
  to 16:30 UK time. The New York Stock Exchange (`XNYS`) trades 09:30 to 16:00 New York
  time, normally 14:30 to 21:00 UK time. The UK and US change their clocks on different
  Sundays, so for a few weeks each year New York opens at 13:30 UK time (15 to 26 March
  and 1 to 5 November 2027). Hand-written times would be wrong in those weeks.
- **Holidays and early closes differ.** From `exchange-calendars` 4.13.4 (Apache 2.0,
  PyPI), checked by running it:
  - 24 Dec 2026: London closes at 12:30, New York at 13:00 New York time (18:00 UK).
  - 28 Dec 2026: London is shut (Boxing Day substitute) and New York is open.
  - 31 Dec 2026: London closes at 12:30, New York trades a full day.
  - 2027 US-only holidays include 18 Jan, 15 Feb, 18 Jun, 5 Jul, 6 Sep, 25 Nov and
    24 Dec; UK-only ones include 29 Mar, 3 May, 31 May (both), 30 Aug and 27 and 28 Dec.
  - Unscheduled closures happen and a library can lag them: London closed for the
    Queen's funeral on 19 Sep 2022, and New York for President Carter's national day of
    mourning on 9 Jan 2025.
- **Trading 212 queues orders placed while a market is closed** and fills them at the
  next open; `extendedHours` lets an order fill outside the normal session
  ([Place a market order](https://docs.trading212.com/api/orders/placemarketorder.md)).
  The order endpoints allow 50 requests a minute.
- **Agent certificates last one hour** (B6), and the issuer only issues to registered
  agents (B47). That gives a cheap, fail-closed way to make a window real.

## Decision

### B121: one calendar, windows computed from it

`exchange-calendars` (pinned, `XLON` and `XNYS`) is the only source of sessions, early
closes and holidays. `config/calendar-overrides.yaml` adds closures the library doesn't
know yet. Window rules live in `config/windows.yaml` as offsets from each market's open
and close, never as clock times. Each morning a scheduler on the Mac computes the day's
windows in UK time and writes them to the journal.

On an ordinary day with both markets open (UK time):

| Window | When | What runs |
|---|---|---|
| Pre-open gate | London open minus 90 minutes (06:30) | Attestation and fitness checks must be green; the calendar check runs; agents that trade today start; the execution agent reconciles with the broker (B57) |
| London session | 08:00 to 16:30 | Execution places the UK orders decided last night, a few minutes after the opening auction; fills are journalled; paper portfolios record their simulated fills |
| New York session | 14:30 to 21:00 | The same for US orders |
| London post-close | After 16:30, once the day's UK closing data has arrived | UK decisions for the live and every paper portfolio. This overlaps the New York session, which is light, so the Mac's day is spread out |
| New York post-close | After 21:00, once the US closing data has arrived | US decisions for live and paper; then the nightly Parquet export to OCI (B111) |
| Overnight batch | From the end of post-close to the next pre-open gate | The nightly backtest loop (B110), evals, OCI sweeps at low priority, backups and the restore check |
| Non-session days | Weekends, and days when both markets are shut | No trading agents at all. Long work: big sweeps, model comparisons (B54, B118), chaos and refusal tests, the restore drill |

Each market is scheduled on its own, so a day when only one market is open (28 Dec 2026,
or a US holiday) gets only that market's windows. An early close moves that market's
post-close window earlier. Post-close windows start when the data's as-of date matches
the session, not on a timer; if the data hasn't arrived by the window's deadline, there
is no decision that day and the digest says so.

### B122: agents exist only inside their windows

Each agent in `config/agents.yaml` names the windows it may run in. The scheduler starts
an agent's container when its window opens and stops it when the window closes or its
work is done, whichever comes first. Two independent checks make a window real, so a
scheduler bug cannot keep an agent alive:

1. The identity issuer refuses a certificate to an agent outside its windows, so an
   overrunning agent loses the appliance within one certificate lifetime (B6).
2. OPA refuses the broker route outside a market session plus a short grace period,
   whatever the agent's certificate says.

If the calendar can't be loaded or the overrides file is invalid, no trading agent
starts that day (fail closed, B120); monitoring is unaffected.

Never stopped by the scheduler: monitoring and alerting (B99 to B102), the watchman and
its dead man's switch, the appliance, the kill switch, the issuer, the heartbeat,
nightly attestation and the local model server (B53), which the batch windows need.

Alerts (B99): any agent container running outside its windows is a digest item; a broker
call outside a session is urgent. The existing "certificates not rotating" alert only
applies while at least one agent is scheduled, otherwise it fires every night.

### B123: the optimiser recommends when a new agent should run

Each agent's registry entry gains a schedule profile: the window kinds it needs, the
market, and an estimate of CPU, GPU, memory and minutes per run. After two weeks of
running, measured figures from Prometheus and `agent_calls` replace the estimates.

A deterministic report (a script, not a model) builds the Mac's and the watchman's load
in 15-minute slots for each day type: both markets open, London only, New York only, and
non-session days. For a proposed agent it suggests the slots that keep the Mac inside
B108's 50 to 60% average and the B31 memory budget, sending CPU-only work to OCI first as
B107 says. It appears as a section of the weekly digest and a dashboard panel. It only
recommends: moving an agent's window is a pull request to `config/agents.yaml`, like any
other registry change (B47).

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Fixed times in cron or launchd | Wrong for several weeks a year when UK and US clocks differ, and on every holiday and early close |
| Keeping all agents running all day | A bigger attack surface for no gain on daily data, and long-lived processes drift from B114's fresh context per run |
| Asking the broker whether a market is open | Ties scheduling to the broker being reachable; the demo account may not match the live one |
| `pandas_market_calendars` | Wraps `exchange-calendars` for these exchanges; one more layer for nothing we need |
| Writing our own holiday rules | Easy to get wrong (substitute days, US Juneteenth, early closes); the library is maintained and testable |
| Letting the optimiser move agents itself | Unreviewed changes to what runs and when, outside B47's pull-request review |
| Running trading agents through the night to use idle capacity | Idle capacity goes to batch work (B106 to B110); trading agents have nothing to do then |

## Consequences

- Most of the Mac's day is free for batch work, which is what B106 to B110 want to fill.
  The overnight and weekend windows become the main home for paper scenarios, backtests
  and evals.
- A daily, dated schedule in the journal shows exactly which agents could run when: an
  easy story for an auditor or a partner such as Fior.
- `exchange-calendars` brings pandas and numpy onto the host side. It is added when the
  scheduler is built, pinned in the lock file, and its holiday data is checked weekly.
- The ops agent (B103) is an SRE agent, not a trading agent: it keeps its own schedule.
- Revisit if the data source becomes intraday (EODHD or similar, B94), which would bring
  real work into the session windows.
- Agreed on 14 Dec 2026. Under the day-one decision freeze, building it waits until the
  `news` agent runs end to end.

## Tests

Planned with the scheduler:

- Windows computed for known days: 24, 28 and 31 Dec 2026, 15 Mar 2027 (US clocks
  changed, UK not), 29 Mar 2027 (London shut), 18 Jan 2027 (New York shut).
- Both calendars define sessions at least 90 days ahead (weekly fitness function).
- The issuer refuses a certificate outside an agent's window; OPA refuses the broker
  route outside a session.
- A missing or invalid calendar starts no trading agent.
- Every registered agent names its windows and a schedule profile.
- The placement report suggests slots that keep the modelled Mac load inside B108 and
  B31 for a sample set of agents.
