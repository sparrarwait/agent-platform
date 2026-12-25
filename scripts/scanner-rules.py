"""Print a fingerprint of the scanner rules that can change with no change here (decision B257).

Only Semgrep's two rule packs and Trivy's configuration checks are fetched fresh for each scan. Every
other scanner's rules come inside a pinned version. Used by .github/workflows/sweep.yml, as key=value.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
import urllib.request

import yaml

# The packs in .github/workflows/security.yml. A test compares them.
PACKS = ("p/default", "p/secrets")
# Trivy 0.7x reads this major version. ghcr.io is where its makers publish it, and has the same content.
CHECKS = "aquasecurity/trivy-checks"
CHECKS_MAJOR = "2"


def fetch(url: str, **headers: str) -> tuple[bytes, dict[str, str]]:
    # Every address is https and written in this file.
    request = urllib.request.Request(url, headers={"User-Agent": "scanner-rules", **headers})
    for wait in (5, 20, None):
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:  # noqa: S310 # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
                return reply.read(), {k.lower(): v for k, v in reply.headers.items()}
        except OSError:
            if wait is None:
                raise
            time.sleep(wait)
    raise AssertionError


def pack(text: bytes) -> str:
    """The rules themselves, in one order, without the notes beside them that change more often."""
    rules = yaml.load(text, getattr(yaml, "CSafeLoader", yaml.SafeLoader))["rules"]
    if len(rules) < 10:
        raise SystemExit("that isn't a whole pack of rules")
    kept = sorted(json.dumps({k: v for k, v in r.items() if k != "metadata"}, sort_keys=True, default=str) for r in rules)
    print(f"{len(rules)} rules", file=sys.stderr)
    return hashlib.sha256("\n".join(kept).encode()).hexdigest()


def main() -> None:
    parts = [pack(fetch(f"https://semgrep.dev/c/{name}")[0]) for name in PACKS]
    token = json.loads(fetch(f"https://ghcr.io/token?scope=repository:{CHECKS}:pull")[0])["token"]
    parts.append(fetch(f"https://ghcr.io/v2/{CHECKS}/manifests/{CHECKS_MAJOR}", Authorization=f"Bearer {token}",
                       Accept="application/vnd.oci.image.manifest.v1+json")[1]["docker-content-digest"])
    print("\n".join(parts), file=sys.stderr)
    print(f"key=scanner-rules-{hashlib.sha256(' '.join(parts).encode()).hexdigest()[:32]}")


if __name__ == "__main__":
    main()
