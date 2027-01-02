# Change log

Choices that are not architecture decisions (B417): a setting, a threshold, how a fix was done, a
tool's version. Each is one line with its pull request. Why it was made is in that pull request, and
how it works is beside the code and in its domain's file.

A choice belongs in [DECISIONS.md](../../DECISIONS.md) instead when an architect would be asked to
defend it: it changes what an agent can reach, where a secret or a record lives, who approves what,
which worker does a job, or it bends a principle.

Rows in DECISIONS.md numbered B415 or lower that have no home in
[config/principles.yaml](../../config/principles.yaml) are the build notes from before this log
began. They are still true unless marked superseded, and they stay where they are.

Add new lines at the end.

| Date | Change | Domain | Pull request |
|---|---|---|---|
| 2026-12-30 | What each part and agent is for is written once, in its domain's file. The learning map, the agent pages and the README's table read it from there, and each domain's own principles are tied to the thirteen | Roadmap and build | 305 |
| 2026-12-30 | A learning page on the four ways to make a model smaller, with reading, and a roadmap option to try it on the Mac | Local model | 307 |
| 2026-12-30 | The one app (B380) no longer waits for the harness work: it is the next build after the compression page. The sandpit now holds the Mac's own pages too, with a made-up password, and its check asks each of their four front pages through the gateway | Roadmap and build | 308 |
| 2026-12-30 | The one sign-in (B365) signs out after 15 minutes unused, not the 30 proposed, and after 12 hours at most. The owner chose the 15. Not built yet | Roadmap and build | 308 |
| 2026-12-30 | You can explain bound identity and inline appliances from memory in the roadmap app. Built before the one app, not with it | Learning | 310 |
| 2026-12-31 | The one sign-in (B365) is built with Authelia and switched off: one address on the Mac's Tailscale name, with the home page behind it. It needs a network rule for port 443, which the owner applies | Security | 317 |
| 2026-12-31 | Each measure (B422) also says what it protects and when it runs, each job that can stop a merge is a measure of its own, and the learning area lists them all as fitness functions on a Checks page. The owner asked for the list and no new agent | Monitoring | 326 |
| 2026-12-31 | The loop check (B422) is tightened after a full review: a half loop that waits for the owner on purpose is marked `waits: you` and is not reported as left open, every closed measure with an alert names the figure that must keep arriving, and each recovery is kept with the days it took. The app gains a loops page and a card on Today for what has gone a week without a fix. Claude reviews every loop once a month until the owner trusts the process | Monitoring | 334 |
| 2026-12-31 | Bars for what was only measured (B422), as starting points the owner agreed: the model's weekly peak between 60% and 90% of its ceiling, no container above 80% of its limit, the limits together no more than twice what is used, and no job twice as slow as usual. Three new measures: every timed job still running, judged by its own rhythm with no list kept by hand, the Mac's share of the tokens not falling by five points in a month, and no alert firing on more than 10 days in 30. All go to the digest | Monitoring | 335 |
| 2026-12-31 | Your marks on the learning area's questions (B180) are kept on the Mac by the app, not by each browser, and backed up with the roadmap. The copy outside the app still keeps its own. The learning menu is one line on a phone | Learning | 336 |
| 2026-12-31 | The local model domain's learning page (B327) is a way through its subjects, in order, with pages, ideas, videos and reading together (`learn/domains/`). Two new topic pages, the harness and search, tools and training, explain the 13 ideas about models and agents that had no full page | Learning | 337 |
| 2027-01-02 | Every page of the app has a chat with the Mac's model, for a question, a comment or a new feature, and one press saves the new ones to a folder on the Mac for Claude. The app also has a page for each area (352) | Roadmap and build | 353 |
