"""The map of the whole local model field, and the four groups code sorts it into (decision B423).

It starts from the registry and Hugging Face's own lists, and finds the smaller copies other people make
of each model. A model joins when two different people have made copies of it, or the registry names it.
No model is asked anything here: names, tags and file sizes decide it all.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from fnmatch import fnmatch
from typing import Any

from agent_platform.agents.model_scout import sources
from agent_platform.agents.model_scout.sources import HUB, REPO, Family
from agent_platform.agents.web import SiteError, when

SHOULD, MIGHT, RESIZE, NEVER = GROUPS = ("should", "might", "resize", "never")
KINDS = ("text-generation", "image-text-to-text", "any-to-any")
SORTS = (*sources.LISTS, "likes")
WANTED = ("safetensors", "tags", "createdAt", "downloads", "gated")
YEAR = timedelta(days=365)
JOIN = 2  # people who have each made a copy
PAGE = 100
# How a copy was squeezed, as its name usually says. The ids are the page's.
METHODS = {
    "ternary": r"ternary", "onebit": r"(?:^|/)bonsai|1[-_]?bit", "mixed": r"optiq|-ud-|gsq-rco|(?:^|[-_/])oq\d|oqe|dynamic|layerfit-mlx",
    "groups": r"tcq|lookatmyquant|exl3|aqlm|vptq", "rotate": r"-tq\d|turboquant|jangh", "aware": r"qa[td]",
    "pruned": r"(?:^|[-_])reap", "calib": r"awq|gptq|dwq|i1-gguf|imatrix",
}
_SQUEEZED = re.compile(r"-(?:int[48]|nvfp4|fp8|awq|gptq|unquantized|unpacked)$", re.I)  # its maker's own copy
_UNSAFE = re.compile(r"uncens|heretic|ablit|obliterat|crack", re.I)  # changed to drop its maker's limits
_SPLIT = re.compile(r"-\d{5}-of-\d{5}")
_HELPER = re.compile(r"mmproj|imatrix|draft|mtp-|assist|dflash|dspark|(?:^|[-_/.])b?f16", re.I)  # not a whole squeezed model


@dataclass(frozen=True)
class Rules:
    fits_gb: float  # a download that leaves room to work in
    tight_gb: float
    near_gb: float  # above this, nobody is close
    fewest_bits: float  # the lowest anyone has made work, on average
    normal_bits: float
    smallest_billions: float
    most_models: int
    follow: tuple[str, ...]  # people whose squeezed copies are looked at by name
    gguf_families: tuple[str, ...]
    gguf_not: tuple[str, ...]
    gguf_types: tuple[str, ...]
    cannot_use: Mapping[str, str]  # copies, and why


@dataclass(frozen=True)
class Original:
    name: str
    billions: float
    licence: str
    created: datetime
    downloads: int
    base: str
    papers: tuple[str, ...]


@dataclass(frozen=True)
class Copy:
    name: str
    size_gb: float
    kind: str  # MLX or GGUF
    bits: float | None
    trouble: str  # why our software can't use it, or ""


def _ask(get: Callable[[str], str], **query: Any) -> list[dict[str, Any]]:
    text = urllib.parse.urlencode([*query.items(), ("limit", PAGE), *(("expand[]", w) for w in WANTED)])
    data = sources.read_json(get(f"{HUB}/api/models?{text}"), "huggingface.co")
    if not isinstance(data, list) or not all(isinstance(m, dict) and isinstance(m.get("tags"), list) for m in data):
        raise SiteError("huggingface.co: the list has changed its form")
    return [m for m in data if REPO.fullmatch(str(m.get("id")))]


def _bases(tags: Iterable[Any], relation: str = "") -> list[str]:
    return [m[1] for t in tags if (m := re.fullmatch(rf"base_model:{relation}({REPO.pattern})", str(t)))]


def original(entry: dict[str, Any]) -> Original | None:
    """What the site says about a model its maker published, or None for a copy, a stub or one nobody may download."""
    tags = [t for t in entry["tags"] if isinstance(t, str)]
    total, created = (entry.get("safetensors") or {}).get("total"), when(entry.get("createdAt"))
    if _bases(tags, "quantized:") or {"mlx", "gguf"} & set(tags) or _SQUEEZED.search(entry["id"]) or type(total) is not int or created is None or entry.get("gated"):
        return None
    downloads = entry.get("downloads")
    return Original(entry["id"], round(total / 1e9, 1), next((t[8:60] for t in tags if t.startswith("license:")), ""), created,
                    downloads if type(downloads) is int else 0, next(iter(_bases(tags)), ""),
                    tuple(t[6:] for t in tags if re.fullmatch(r"arxiv:\d{4}\.\d{4,5}", t))[:3])


def made_from(entry: dict[str, Any]) -> str:
    """The model this one is a squeezed copy of, or "" if it is nobody's copy."""
    held = _bases(entry["tags"], "quantized:") or (_bases(entry["tags"]) if {"mlx", "gguf"} & set(entry["tags"]) else [])
    return held[0] if held else ""


def plain(name: str) -> str:
    """The model's own name, without who published it or how it was squeezed."""
    return re.sub(r"(?:-mlx)?(?:-\d+bit)?$", "", name.split("/")[-1].lower())


def one(get: Callable[[str], str], name: str) -> dict[str, Any]:
    text = urllib.parse.urlencode([("expand[]", w) for w in WANTED])
    data = sources.read_json(get(f"{HUB}/api/models/{name}?{text}"), "huggingface.co")
    if not isinstance(data, dict) or not isinstance(data.get("tags"), list) or data.get("id") != name:
        raise SiteError(f"huggingface.co: no details for {name}")
    return data


def popular(get: Callable[[str], str]) -> list[dict[str, Any]]:
    """What people talk about first, then what they use."""
    found: dict[str, dict[str, Any]] = {}
    for sort in SORTS:
        for kind in KINDS:
            for entry in _ask(get, pipeline_tag=kind, sort=sort, direction=-1):
                found.setdefault(entry["id"], entry)
    if not found:
        raise SiteError("huggingface.co: no models in the list")
    return list(found.values())


def copies_of(get: Callable[[str], str], name: str) -> list[dict[str, Any]]:
    return _ask(get, filter=f"base_model:quantized:{name}", sort="downloads", direction=-1)


def followed(get: Callable[[str], str], people: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Squeezed copies by the people we follow, by original. Some are tagged as tuned and not as squeezed."""
    found: dict[str, list[dict[str, Any]]] = {}
    for person in people:
        for entry in _ask(get, author=person, sort="downloads", direction=-1):
            if {"mlx", "gguf"} & set(entry["tags"]):
                for base in _bases(entry["tags"])[:1]:
                    found.setdefault(base, []).append(entry)
    return found


def bits(name: str) -> float | None:
    """How many bits a weight, as the copy's name says."""
    m = re.search(r"(\d(?:\.\d+)?)[-_]?bits?(?![a-z])|(?<![a-z])oq(\d(?:\.\d)?)|(?<![a-z])tq(\d)|-q(\d)(?!\d)|(?:fp|int)([48])(?!\d)", name.lower())
    return float(next(g for g in m.groups() if g)) if m else None


def methods(names: Iterable[str]) -> list[str]:
    held = [n.lower() for n in names]
    return [k for k, pattern in METHODS.items() if any(re.search(pattern, n) for n in held)]


def worth_sizing(entries: Sequence[dict[str, Any]], follow: Collection[str], billions: float, rules: Rules) -> list[dict[str, Any]]:
    """The copies most likely to be the smallest, and one at normal quality. Asking the size of all of them would take hours."""
    def low(e: dict[str, Any]) -> float:
        return bits(e["id"]) or 99
    entries = [e for e in entries if not _UNSAFE.search(e["id"])]
    mlx = sorted((e for e in entries if "mlx" in e["tags"]), key=low)
    chosen = mlx[:2] + [e for e in mlx if low(e) == rules.normal_bits][:1]
    chosen += [e for e in mlx if e["id"].split("/")[0] in follow][:3]
    chosen += [e for e in mlx if bits(e["id"]) is None and methods([e["id"]])][:2]  # squeezed, and doesn't say how far
    if billions * rules.normal_bits / 8 > rules.fits_gb:  # only then is an ordinary GGUF worth asking about
        gguf = [e for e in entries if "gguf" in e["tags"] and "mlx" not in e["tags"]]
        chosen += [e for e in gguf if e["id"].split("/")[0] in follow][:2]
    return list({e["id"]: e for e in chosen}.values())


def sized(get: Callable[[str], str], entry: dict[str, Any], family: Family | None, rules: Rules, billions: float) -> Copy | None:
    """The copy's real download: for MLX all its files, for GGUF the smallest whole model our software reads, or else the smallest."""
    name = entry["id"]
    listed = sources.read_json(get(f"{HUB}/api/models/{name}/tree/main?recursive=true"), "huggingface.co")
    files = {f["path"]: f["size"] for f in listed if isinstance(f, dict) and f.get("type") == "file"
             and isinstance(f.get("path"), str) and type(f.get("size")) is int} if isinstance(listed, list) else {}
    trouble = next((why for pattern, why in rules.cannot_use.items() if fnmatch(name.lower(), pattern.lower())), "")
    least = billions / 8  # under one bit a weight it is a helper, or part of a model
    if "mlx" in entry["tags"]:
        size = round(sum(files.values()) / 1e9, 1)
        return Copy(name, size, "MLX", bits(name), trouble) if size >= least else None
    whole: dict[str, int] = {}
    for path, size_b in files.items():
        if path.endswith(".gguf") and not _HELPER.search(path):
            whole[_SPLIT.sub("", path)] = whole.get(_SPLIT.sub("", path), 0) + size_b
    held = sorted((round(n / 1e9, 1), p) for p, n in whole.items() if n / 1e9 >= least)
    if not held:
        return None
    if not trouble and (not family or family.name not in rules.gguf_families or any(fnmatch(name.lower(), p.lower()) for p in rules.gguf_not)):
        trouble = "our model software doesn't read this kind of file for this family"
    reads = [h for h in held if re.search(rf"[-_.](?:{'|'.join(rules.gguf_types)})(?:_[SML])?\.gguf$", h[1])]
    if not trouble and not reads:
        trouble = "our model software doesn't read this way of squeezing"
    return Copy(name, (held if trouble else reads)[0][0], "GGUF", None, trouble)


def sort_into(billions: float, copies: Sequence[Copy], family: Family | None, by_base: bool, rules: Rules,
              sibling_gb: float | None = None) -> tuple[str, str, str]:
    """The group, why, and what would change it. `by_base`: only the model it was built from is on our software's list."""
    usable = sorted((c for c in copies if not c.trouble), key=lambda c: c.size_gb)
    normal = next((c for c in usable if c.kind == "MLX" and (c.bits or 0) >= rules.normal_bits and c.size_gb <= rules.fits_gb), None)
    smallest = min(copies, key=lambda c: c.size_gb, default=None)
    if normal and family and not family.experimental and not by_base:
        return SHOULD, f"A normal copy is {normal.size_gb} GB, and our model software fully supports {family.name}.", "A pass on your own tests."
    if usable and usable[0].size_gb <= rules.tight_gb:
        if normal:
            why, change = f"A normal copy is {normal.size_gb} GB.", "A test that it loads."
        elif usable[0].size_gb <= rules.fits_gb:
            why = f"It fits only when squeezed hard. The smallest copy our software might load is {usable[0].size_gb} GB."
            change = "A trial to see how much quality the squeezing cost."
        else:
            why = f"The smallest copy our software might load is {usable[0].size_gb} GB, a tight fit."
            change = f"A copy under {rules.fits_gb:g} GB, or a trial with short questions."
        if not family:
            why += " Our model software doesn't list it."
        elif by_base:
            why += f" It is built on {family.name}, which our model software lists, but isn't listed itself."
        elif family.experimental:
            why += f" Our model software calls its support for {family.name} experimental."
        return MIGHT, why, change
    found = ""
    if smallest and smallest.trouble:
        found = f"The smallest copy is {smallest.size_gb} GB, but {smallest.trouble}."
        found += f" The next is {usable[0].size_gb} GB." if usable else ""
    elif smallest:
        found = f"The smallest copy our software might load is {smallest.size_gb} GB."
    if not usable and billions * rules.normal_bits / 8 <= rules.fits_gb:
        return RESIZE, found or "Nobody has published a copy our model software reads.", \
            f"Someone making one. At {rules.normal_bits:g} bits it would be about {billions * rules.normal_bits / 8:.1f} GB."
    near = min([c.size_gb for c in copies] + ([sibling_gb] if sibling_gb else []), default=None)
    if billions * rules.fewest_bits / 8 <= rules.tight_gb or (near is not None and near <= rules.near_gb):
        if not found or (sibling_gb and sibling_gb == near):
            found = f"{found} The model it is built on has a copy of {sibling_gb} GB." if sibling_gb else found or "No small copy was found."
        return RESIZE, found.strip(), f"A copy averaging {rules.fits_gb * 8 / billions:.1f} bits a weight would be {rules.fits_gb:g} GB."
    return NEVER, f"{found} At {rules.fewest_bits:g} bits a weight it would be {billions * rules.fewest_bits / 8:.0f} GB.".strip(), \
        "Nothing on this Mac. Watch for a smaller version."


def moves(before: Mapping[str, str], after: Mapping[str, str], unread: Collection[str]) -> dict[str, list[Any]]:
    """What changed since last time. A model that couldn't be read this week hasn't left."""
    return {"joined": [n for n in after if n not in before],
            "left": [n for n in before if n not in after and n not in unread],
            "moved": [[n, before[n], g] for n, g in after.items() if n in before and before[n] != g]}


def row(o: Original, copies: Sequence[Copy], entries: Sequence[dict[str, Any]], family: Family | None, verdict: tuple[str, str, str],
        registry: Sequence[str]) -> dict[str, Any]:
    names = [e["id"] for e in entries]
    people: dict[str, int] = {}
    for n in names:
        people[n.split("/")[0]] = people.get(n.split("/")[0], 0) + 1
    return {"n": o.name, "b": o.billions, "g": verdict[0], "why": verdict[1], "ch": verdict[2], "fam": family.name if family else "",
            "lic": o.licence, "at": o.created.date().isoformat(), "base": o.base, "seen": len(names), "reg": list(registry),
            "cs": [[c.name, c.size_gb, c.kind, c.trouble] for c in sorted(copies, key=lambda c: c.size_gb)[:6]],
            "sh": list(people)[:20], "ms": methods(names), "arx": list(o.papers)}
