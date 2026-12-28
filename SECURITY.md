# Security policy

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting ("Report a vulnerability" on the
Security tab):
<https://github.com/sparrarwait/agent-platform/security/advisories/new>

Do not open a public issue.

## If a credential leaks, or anything else goes wrong

Follow [the incident plan](docs/incident-plan.md). For a credential:

1. Revoke it at the provider first.
2. Rotate it in OCI Vault second.
3. Investigate third, and record what happened in `DECISIONS.md` if it changes a decision.

## Controls in this repository

- Secret scanning: gitleaks in pre-commit and CI, plus GitHub secret scanning and push protection.
- Every check on a pull request is compulsory (B246).
- Static analysis: CodeQL and Semgrep. SonarQube Cloud adds advice on code quality (B248).
- Dependencies: Dependabot, OSV-Scanner. A pull request can't bring in a package or container image with a known flaw it could avoid (B245). All the code is scanned every night, and again when a scanner's rules change (B257). The Mac also checks what it runs six times a day (B256), and serious flaws are fixed within 14 days (B231).
- Configuration: Trivy (infrastructure as code, containers), zizmor and actionlint (workflows).
- Our own web pages: attacked with OWASP ZAP whenever they change (B247).
- Supply chain: actions pinned to commit SHAs (enforced by a test), OpenSSF Scorecard.
- A canary test proves the secret scanner still fires.
- Threats: [the threat model](docs/threat-model.md), and a card for each agent that CI checks before it can go live.
- Standards: NIST and NCSC controls mapped to tests, with a gap report ([docs/compliance](docs/compliance/REPORT.md)).
