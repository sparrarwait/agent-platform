# B113 to B120: Context engineering

- **Status:** B113 to B119 Proposed; B120 Agreed (Chris, 13 Dec 2026)
- **Date:** 2026-12-13

## Context

Chris asked whether context rot was covered: language models get less reliable as their
input grows, long before the window is full, and old or undated facts sit in context
looking as current as new ones. A review of every decision, the reference design, the day
one playbook and the agent registry on 13 Dec 2026 found the platform already avoids the
worst of it by shape, but nothing set, measured or enforced how much goes into a context,
how old it is, or what shape it arrives in. None of the agent decisions mentioned tokens,
and the evals (B55) used short prompts only.

What the research says (checked 13 Dec 2026):

- Chroma tested 18 models and found accuracy falls with input length even on simple tasks;
  one distracting passage measurably hurts, and the effect is worse when the question and
  the answer are worded differently. <https://www.trychroma.com/research/context-rot>
- Anthropic's guidance treats context as a finite attention budget: the smallest set of
  high-signal tokens, retrieval just in time rather than loading everything up front, lean
  tool results, sub-agents with clean contexts that return condensed results, and
  compaction or fresh sessions for long tasks.
  <https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents>
- Claude's context editing clears old tool results and thinking, but invalidates the prompt
  cache when it clears, and only applies to Claude.
  <https://platform.claude.com/docs/en/build-with-claude/context-editing>
- Prompt caching reads cost a tenth of the input price or less, and a change early in the
  prompt (tools, then system, then messages) invalidates everything after it.
  <https://platform.claude.com/docs/en/build-with-claude/prompt-caching>; LiteLLM passes
  `cache_control` through to Anthropic. <https://docs.litellm.ai/docs/completion/prompt_caching>
- 4-bit quantised models match full precision at 8k tokens but lose up to 23% on average at
  128k, while 8-bit stays within about 5%. <https://arxiv.org/abs/2505.20276> B54's
  comparison uses short prompts only.

## What was already covered

| Practice | Where |
|---|---|
| Short-lived contexts | A1: every agent is a scheduled batch job |
| Narrow input | B90, S1: the agent sees only the screen's shortlist |
| Structured output, no repair loops | The agent contract's validated `AgentVerdict`; a failure skips the agent for the run |
| Point-in-time data | I7, S8, "no forward-looking data in prompts" (market data only) |
| Call logging | `agent_calls`: prompt hash, prompt and response |
| Small tool sets | B103, B104: `ops` reads only Prometheus, Loki and the journal |
| External memory | B39: the journal |
| Evals | B55: deterministic, with injection cases |

## Gaps, ranked

1. No context budget per call (B113). The root gap, worst on the local model's 8k window.
2. Run length and resets weren't rules, and compaction was undecided (B114).
3. Tool output was unbounded (B116).
4. Handoffs between agents weren't specified (B115).
5. Degradation wasn't measured, and the quantisation choice ignored it (B118).
6. Text had no freshness rule (B117).
7. Prompts weren't inventoried or ordered for caching (B119).

B120 records Chris's principle that enforcement and optimisation at every level are a
standing priority.

## Decision

See the rows in [DECISIONS.md](../../DECISIONS.md#context-engineering). The limits live in
[config/context.yaml](../../config/context.yaml) and are enforced by
[context.py](../../src/agent_platform/context.py) from this pull request on.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Fill the window and trust the model | Quality falls as context grows; also the most expensive option |
| Truncate to fit | Drops instructions or evidence silently |
| Long-running agents with compaction | Summaries lose detail that the audit trail needs; fine for ops triage, not for money |
| Context editing alone | Claude only, and every clear invalidates the prompt cache |
| A model-graded long-context eval | B55 already rejected model grading for cost and noise |

## Consequences

Every agent needs a budget before it can call a model, so adding an agent now means editing
two files (`agents.yaml` and `context.yaml`); a test keeps them in step. The budgets are
starting values: B118's telemetry and long-context evals are how they get tuned. If an agent
regularly needs more than its budget, the answer is better retrieval or a sub-agent, not a
bigger budget.

| Decision | Settle before | Playbook step |
|---|---|---|
| B113, B114, B116, B119 | First agent | 4.5 `ops` agent |
| B118 (eval cases) | The quantisation choice | 4.3 local model comparison |
| B115, B117 | First decision-making agent | 6d veto pass, wave 7 `news` |
| B118 (telemetry and graphs) | Running agents | Wave 8 loop |

## Tests

`tests/test_context.py` proves every registered agent has a budget, budgets fit their
windows, over-budget calls and oversized tool results are refused rather than truncated,
turn caps hold, stale and undated items are left out, and an agent with no Claude money has
no Claude context. The rest is listed as `review` notes in
[enforcement.yaml](enforcement.yaml) until the agents are built.
