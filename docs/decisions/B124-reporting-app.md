# B124 to B127: The reporting app

- **Status:** Agreed (signed off 2026-12-14)
- **Date:** 2026-12-14

## Context

On 14 Dec 2026 Chris set out what he wants to read about the platform. He will read it on
the Mac, because reports are hard to read on a phone, and it should start in APEX and get
polish later. It needs four sections:

1. **Infrastructure:** utilisation, what times things run, how much capacity is spare,
   and where we stand against the OCI limits.
2. **Investment report:** the real money and how it is doing, beside the paper scenarios.
3. **Strategies:** a description of each strategy in play, and whether a change is coming.
4. **Changes:** how many changes were made, and for optimisation changes, whether they
   paid off.

Nothing is done from the app. It is read-only.

What the repo already decides:

- Grafana on the Mac shows live operations (B8, B100, B108). It stays the place to look
  during an incident.
- The Always Free Autonomous Database holds a one-way nightly copy for APEX, Graph and
  OML (B35). The copy travels as Parquet through a private bucket (B111), and heavy
  analysis runs inside the database (B109).
- Chris's devices reach APEX through the watchman's port 3129, which reaches only that
  database's APEX host (B38, `infra/tailscale`).
- Telegram and the weekly digest carry anything that needs attention (B17, B99).

APEX can now be kept as code. APEX 26.1 adds APEXlang, a text format for a whole
application that SQLcl can export, validate and import, so the app can be reviewed in
pull requests like the Grafana dashboards (B100). Checked 14 Dec 2026:
[Using SQLcl with APEXlang](https://docs.oracle.com/en/database/oracle/apex/26.1/apxdc/using-sqlcl-apexlang.html),
[APEXlang in practice](https://blogs.oracle.com/apex/apexlang-in-practice-export-edit-validate-and-import-oracle-apex-applications).
Autonomous Database upgrades APEX by itself, so the database's APEX version is checked on
setup day before the first import.

## Decision

### B124: one read-only APEX app, kept as code

The reporting app is a single APEX application whose APEXlang source lives in `apex/`,
reviewed by pull request and imported with SQLcl. It parses as a reporting schema that
has only `SELECT` on views over the loaded copy. It has no forms, no page processes that
change data and no REST calls out. It is laid out for a desktop browser, and has no phone
layout until Chris asks for one. The import runs from Chris's admin account on the Mac
with a short-lived credential, like OpenTofu applies (B96). The platform account never
holds a database credential (B111).

The pages:

| Section | Pages | Data |
|---|---|---|
| Infrastructure | Utilisation by day against the B108 bands (Mac CPU, GPU and memory against B31; watchman; database); a timeline of what ran when (agent windows, the nightly loop, sweeps, the export) against the UK and US sessions; spare capacity, shown as how many more paper scenarios would fit at the measured cost of one; OCI Always Free usage against each limit, and spend against the $1 tripwire (B19) | B125 |
| Investment report | **Real money:** the Trading 212 ISA's holdings, cash, contributions and return, money-weighted because £30 arrives every month (B95), against the same contributions put into a benchmark tracker on the same days. **Paper:** a league table of scenarios, equity curves, drawdowns, and which scenarios are near the promotion bar | Journal and scenario results (B111) |
| Strategies | One card for each strategy: its status (live, paper or retiring), what it does in plain English, since when, its recent results, and a **change coming** flag | B127 |
| Changes | Changes made by week and month, split by kind; for each optimisation, its metric before and after, and whether it met its target | B126 |

Every page states the date of the data it shows. The copy is nightly, so the app shows
last night's position, not live figures. Grafana stays the live view.

### B125: the nightly copy also carries infrastructure, limits, strategies and changes

Refines B111. As well as journal rows, scenario results, agent costs and eval scores, the
nightly Parquet export carries:

- **Utilisation:** daily summaries from Prometheus (average and peak CPU, GPU and memory
  per host, hours inside and outside the B108 band). Summaries only, never raw series,
  so the copy stays small.
- **Run times:** the start, end and outcome of each scheduled job, from the journal.
- **Strategy cards and the change log:** read from the repository at the commit the Mac
  is running (B127, B126).

OCI limits and spend are collected on the OCI side, not on the Mac: a daily job in the
database uses its resource principal to read the Limits service (resource availability
for each Always Free limit) and the Usage API (spend this month), with a policy that
allows only those reads. If the database's PL/SQL SDK can't reach either service, the
job moves to the watchman at the lowest priority (B108). The Mac gets no new OCI access.

### B126: every change says what kind it is; optimisations say how they will be judged

Every pull request states its kind in the PR template: `optimisation`, `fix`, `feature`,
`decision` or `chore`. An optimisation also names:

- the metric it should move, from a catalogue in `config/report-metrics.yaml` (each entry
  names where the metric comes from and which direction is better);
- its target, such as "Mac CPU over the working day down 5 points";
- the comparison window, 14 days by default.

CI fails a pull request that has no kind, or an optimisation whose metric isn't in the
catalogue. The repository squashes merges with the pull request's description as the
commit message (`squash_merge_commit_message = "PR_BODY"` in `infra/github`, B22), so
these fields travel in git history. The nightly export reads them from the Mac's own
checkout, with no GitHub token.

The benefit of an optimisation is the metric's average over the window before the commit
was deployed against the same window after it, with the change in percent and whether
it met its target. Two optimisations on the same metric inside one window are shown as
"can't separate".

### B127: strategy cards live in the repository

Each strategy has a file `strategies/<id>.md` with front matter (`status`, `since`,
`scenarios` it runs as, `changes` it is affected by, given as decision numbers) and a
short plain-English description written for Chris, not for an agent. A strategy shows
**change coming** while any decision in its `changes` list is Proposed, or Agreed with its
state still `planned` in `enforcement.yaml`. That reuses the decision log, so nothing
extra has to be kept up to date by hand.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| A custom web front end now | More code and another exposed service; Chris wants APEX first and polish later |
| Building the app by hand in the APEX builder | Unreviewed, can't be rebuilt, drifts from the repo (the reason for B100) |
| Putting the investment and change reports in Grafana | Grafana here reads live Prometheus and Loki on the Mac; the reports need the joined daily history that the database already holds (B109) |
| Raw Prometheus series in the nightly copy | Large, and the report only needs daily summaries |
| Reading OCI limits from the Mac | Gives the Mac's OCI identity more reach than B61 allows |
| Reading pull requests from the GitHub API for the change report | Needs a token on the Mac; the squash commit already carries the fields |
| Judging optimisations by eye on the charts | Not repeatable; the metric and target must be set before the change, or any result can be read as a win |
| A phone layout | Chris reads reports on the Mac |

## Consequences

- Chris gets one place to read infrastructure, money, strategies and change, a day
  behind live.
- Every pull request has one more required field, and optimisations need a measurable
  metric before they merge. That is the habit B120 asks for.
- The B111 export grows, and the database needs a narrow policy to read limits and usage.
- The import needs SQLcl and a database credential in Chris's admin account. CI needs
  SQLcl (Java) to validate APEXlang.
- Revisit if APEXlang doesn't reach the Always Free database's APEX version, if Chris
  wants to read on a phone, or if the app needs anything that writes.

## Tests

- **B124:** a test that `apex/` validates with SQLcl in CI; a test that the APEXlang
  source has no data-changing page processes, forms or outbound REST sources; an
  OpenTofu or SQL test that the reporting schema holds only `SELECT` grants.
- **B125:** tests that the export writes the utilisation, run-time, strategy and change
  tables to the reporting bucket, and that utilisation rows are daily summaries; a policy
  test that the database's new grant allows only reading limits and usage.
- **B126:** a CI test that fails a pull request with no kind, or an optimisation with a
  metric outside the catalogue; an `infra/github` test for the squash commit setting;
  a unit test of the before and after calculation, including the "can't separate" case.
- **B127:** a test that every strategy file has valid front matter and that every
  decision it lists exists.

## Built on 23 December 2026

B176 and B177 change how two parts work: the facts travel as one JSON file, and the app is
installed over HTTPS from SQL that CI proves was made from `apex/`. The steps:

1. Change `apex/`, run `./scripts/build-reporting-app.sh`, and commit both.
2. After the merge, run `./scripts/reporting-db.sh app` from the admin account. It needs the
   Oracle sign-in and the ADMIN password. The first time, choose the report's password and save it
   in Bitwarden as `oci-reporting-app`; after that, press Return to keep it.
3. Open the report at `/ords/r/reporting/report/` on the database's address
   (`tofu -chdir=infra/oci output reporting_apex_url`) and sign in as `reader`. On the Mac, Safari
   gets there by the proxy rule in B178.

The facts arrive after the next playbook run, which installs their nightly job.
