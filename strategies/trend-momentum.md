---
name: Rising shares, steadily
status: paper
since: 2026-12-23
scenarios: []
changes: [B90, B92, B137, B147, B190]
---
Buys shares that have been rising for a year, and prefers the ones that rose steadily over the
ones that jumped. It only considers a share that is above its own average price of the last 200
days, and buys nothing at all while the US market as a whole is below its average.

It reviews about once a month and buys at most two shares each time. No share may be more than
10% of the money, and at least 10% stays in cash. Each share is sold if it falls about 12% below
what was paid, and that selling price can go up but never down.

The database is testing thousands of variations of these rules on past prices. A variation only
counts if it beats the same rules on shuffled prices, which shows it wasn't luck. The current
rules, and each variation that passes, also run forward day by day with $10,000 of pretend money.
No order goes to a broker.
