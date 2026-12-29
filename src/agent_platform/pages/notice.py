"""Oracle's security test notice: its words, its dates and what goes in its form (decision B348).

The words and field names are here, in public. Everything about you is in one folder on the Mac,
`details.json` beside Oracle's blank `form.pdf`, and is only put together when the page shows it
to you or the mail gate sends it. Standard library only, because the page uses it too.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

FORM = "oracle-test-notice"
ATTACHMENT = "security-testing-request-form.pdf"
DETAILS, BLANK = "details.json", "form.pdf"
MOST_FORM = 2_500_000  # Microsoft takes under 3 MB in one request

# What you are asked for once, on the Mac. None of it may be written into this repository.
PRIVATE = {
    "first_name": "First name", "last_name": "Surname",
    "office_phone": "Phone number", "backup_phone": "Backup phone number (Enter for none)",
    "street": "Street", "city": "Town or village", "county": "County", "postcode": "Postcode",
    "email": "Email address Oracle should reply to", "tenancy": "Oracle tenancy name",
    "home_ip": "Home internet (public) address",
    "private_ip": "The watchman's private address", "tailnet_ip": "The watchman's Tailscale address",
}
OPTIONAL = ("backup_phone",)

SUBJECT = "Security testing notification: OCI Compute instance, {start} to {end}"
BODY = """Hello,

Under the Oracle Cloud Customer Security Testing Policy, I am giving notice of a security test of a resource in my own \
OCI tenancy: one Compute instance. It will run from {start} to {end} and use a gentle nmap port and service scan, with \
no load or denial-of-service testing. I will not test OCI services, the console or APIs.

The completed request form is attached.

Kind regards,
{first_name}
"""

NOTICE_DAYS = 5  # Oracle asks for five business days
# England's bank holidays. A start past the last year listed is refused, so the list can't go stale unnoticed.
HOLIDAYS = frozenset(date.fromisoformat(d) for d in (
    "2026-12-25", "2026-12-28", "2027-01-01", "2027-03-26", "2027-03-29", "2027-05-03", "2027-05-31",
    "2027-08-30", "2027-12-27", "2027-12-28"))
LAST_YEAR = 2027


def earliest_start(sent: date) -> date:
    """The first Monday with five full working days between it and the day of sending."""
    day, full = sent + timedelta(days=1), 0
    while full < NOTICE_DAYS:
        full += day.weekday() < 5 and day not in HOLIDAYS
        day += timedelta(days=1)
    return day + timedelta(days=-day.weekday() % 7)


def check_start(start: str, today: date) -> date:
    """The start date, if it is a Monday far enough off. Raises ValueError with words for the owner."""
    try:
        day = date.fromisoformat(start)
    except ValueError:
        raise ValueError("the start date must be written like 2027-01-18") from None
    if day.weekday() != 0 or day.year > LAST_YEAR:
        raise ValueError(f"testing must start on a Monday, no later than {LAST_YEAR}")
    if day < earliest_start(today):
        raise ValueError(f"Oracle needs five working days: the earliest start now is {earliest_start(today)}")
    return day


def _long(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def words(start: str, first_name: str = "{first_name}") -> tuple[str, str]:
    """The subject and body. Without a name they are what a draft holds."""
    day = date.fromisoformat(start)
    say = {"start": _long(day), "end": _long(day + timedelta(days=4)), "first_name": first_name}
    return SUBJECT.format(**say), BODY.format(**say)


def read_details(folder: Path) -> dict[str, str]:
    found = json.loads((folder / DETAILS).read_text())
    if not isinstance(found, dict) or set(found) != set(PRIVATE) or not all(isinstance(v, str) for v in found.values()):
        raise ValueError("the private details aren't in the expected form")
    return found


def fields(you: dict[str, str], start: str, today: str) -> dict[str, str]:
    """Every value written into Oracle's form, by the form's own field names (`Lsst name` is theirs)."""
    day = date.fromisoformat(start)
    end = day + timedelta(days=4)
    address = {"Street": you["street"], "City": you["city"], "State": you["county"], "Postal code": you["postcode"],
               "Country": "United Kingdom"}
    return {
        "First name": you["first_name"], "Lsst name": you["last_name"], "Organization": "Individual use",
        "Office phone": you["office_phone"], "Backup phone": you["backup_phone"],
        **{f"6. {key}": value for key, value in address.items()},
        "13": "No",
        "15. First name": you["first_name"], "15. Last name": you["last_name"], "15. Email": you["email"],
        "15. Phone": you["office_phone"], "15. Backup phone": you["backup_phone"],
        **{f"16. {key}": value for key, value in address.items()},
        "20": f"{day:%A} {_long(day)}, 09:00 GMT",
        "21": f"{end:%A} {_long(end)}, 17:00 GMT",
        "22": ('OCI Compute: one instance, "watchman", in our own tenancy.\n'
               f"Tenancy name: {you['tenancy']}\nTarget IP (private; no public IP): {you['private_ip']}\n"
               f"Tailscale IP used for the scan: {you['tailnet_ip']}\nURLs / APIs: none"),
        "23": f"Home public IP: {you['home_ip']}\nThe scan reaches the instance over our own Tailscale network.",
        "24": "None. The testing is unauthenticated.",
        "25": "nmap port and service scan, at a gentle rate. No exploitation, load or denial-of-service testing.",
        "26": ("To test the security of resources configured within our own OCI tenancy (the watchman instance). "
               "We will not test OCI services, the console or OCI APIs."),
        "Today's date": today,
    }


def fingerprint(raw: bytes, folder: Path | None) -> str:
    """What a yes is a yes to: the draft and, for the notice, the private details and the blank form."""
    whole = hashlib.sha256(raw)
    try:
        dated = "start" in json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        dated = False
    if dated and folder is not None:
        for name in (DETAILS, BLANK):
            path = folder / name
            if path.is_file():
                whole.update(hashlib.sha256(path.read_bytes()).digest())
    return whole.hexdigest()
