"""cty.dat (AD1C Big CTY): callsign prefix → DXCC entity, zones, continent."""

import re
import time
import urllib.request
from pathlib import Path

from jtcon import __version__


CTY_DAT_URL     = "https://www.country-files.com/cty/cty.dat"
CTY_DAT_DEFAULT = Path.home() / ".jtcon_cty.dat"
CTY_MAX_AGE_DAYS = 30   # re-download cty.dat when the cached copy is older


# ══════════════════════════════════════════════════════════════════════════════
#  cty.dat parser
# ══════════════════════════════════════════════════════════════════════════════

_OVERRIDE_RE = re.compile(r"[\(\[\{<~][^\)\]\}>~]*[\)\]\}>~]")


def _strip_overrides(token: str) -> tuple:
    overrides = {}
    m = re.search(r"\((\d+)\)", token)
    if m:
        overrides["cqz"] = int(m.group(1))
    m = re.search(r"\[(\d+)\]", token)
    if m:
        overrides["ituz"] = int(m.group(1))
    m = re.search(r"\{([A-Z]+)\}", token)
    if m:
        overrides["continent"] = m.group(1)
    clean = _OVERRIDE_RE.sub("", token).strip()
    return clean, overrides


# cty.dat's WAE-only entities (primary prefix starting with *) and the DXCC
# entity each belongs to: an IG9 QSO counts toward Italy for DXCC.  Vienna's
# 4U1VIC counts as Austria (unlike 4U1ITU and 4U1UN, which are entities).
WAE_DXCC_PARENTS = {"*4U1V": "OE", "*GM/S": "GM", "*IG9": "I", "*IT9": "I",
                    "*JW/B": "JW", "*TA1": "TA"}


# KG4 is Guantanamo Bay only with a two-letter suffix (KG4AB); KG4 with one or
# three letters (KG4A, KG4ABC) is an ordinary US call.  cty.dat lists KG4 as a
# prefix of Guantanamo, so lookup() puts the others back in the US.
_US_KG4_RE = re.compile(r"KG4(?:[A-Z]|[A-Z]{3})")


_PORTABLE_SUFFIXES = frozenset({"P", "M", "MM", "AM", "QRP", "QRPP", "A", "B"})


class CtyDat:
    def __init__(self):
        self._exact:    dict = {}
        self._prefixes: list = []    # (prefix, entry), longest first
        self._by_prefix: dict = {}   # prefix -> entry; the first listed wins
        self.entities:  list = []    # one entry per record, in file order

    def load(self, path: Path) -> None:
        self._parse(path.read_text(encoding="utf-8", errors="replace"))

    def _parse(self, text: str) -> None:
        for record in re.split(r"\n(?=[A-Z*])", text):
            lines = record.strip().splitlines()
            if not lines:
                continue
            parts = [p.strip() for p in lines[0].split(":")]
            if len(parts) < 8:
                continue
            try:
                base = {
                    "country":        parts[0].lstrip("*"),
                    "cqz":            int(parts[1]),
                    "ituz":           int(parts[2]),
                    "continent":      parts[3],
                    "latitude":       float(parts[4]),
                    "longitude":      -float(parts[5]),
                    "primary_prefix": parts[7].rstrip(";").strip(),
                }
            except (ValueError, IndexError):
                continue
            self.entities.append(base)
            body = " ".join(lines[1:]).split(";")[0]
            for raw in body.split(","):
                raw = raw.strip()
                if not raw:
                    continue
                exact = raw.startswith("=")
                clean, overrides = _strip_overrides(raw.lstrip("="))
                if not clean:
                    continue
                entry = {**base, **overrides}
                if exact:
                    self._exact[clean.upper()] = entry
                else:
                    self._prefixes.append((clean.upper(), entry))
        self._prefixes.sort(key=lambda x: len(x[0]), reverse=True)
        for prefix, entry in self._prefixes:
            self._by_prefix.setdefault(prefix, entry)
        self._set_dxcc()

    def _set_dxcc(self) -> None:
        """Give every entry its DXCC entity's prefix ("dxcc"): its own, or for a
        WAE-only entity its parent's.  A WAE entity missing from
        WAE_DXCC_PARENTS goes to the DXCC entity whose prefix starts its own
        (*XX9/b → XX), or keeps its own prefix if there's none."""
        dxcc = {e["primary_prefix"].upper() for e in self.dxcc_entities()}
        parents = {}
        for e in self.entities:
            pp = e["primary_prefix"].upper()
            if pp.startswith("*"):
                parent = WAE_DXCC_PARENTS.get(pp)
                if parent not in dxcc:
                    bare = pp[1:].split("/")[0]
                    parent = next((bare[:n] for n in range(len(bare), 0, -1)
                                   if bare[:n] in dxcc), pp)
                parents[pp] = parent
        for e in [*self.entities, *self._exact.values(), *(e for _, e in self._prefixes)]:
            pp = e["primary_prefix"].upper()
            e["dxcc"] = parents.get(pp, pp)

    def lookup(self, callsign: str) -> dict | None:
        call = callsign.upper().strip()
        if call in self._exact:
            return dict(self._exact[call])
        # Drop operating-condition suffixes (/P, /QRP) and call-area digits (/7).
        parts = [p for p in call.split("/")
                 if p and p not in _PORTABLE_SUFFIXES and not p.isdigit()]
        if not parts:
            return None
        if len(parts) == 1:
            if _US_KG4_RE.fullmatch(parts[0]) and "K" in self._by_prefix:
                return dict(self._by_prefix["K"])
            return self._prefix_match(parts[0])
        # Compound call such as KH6/W1ABC or W1ABC/VP2E: the shorter part is
        # the location prefix and decides the entity.
        a, b = parts[0], parts[-1]
        prefix, home = (a, b) if len(a) <= len(b) else (b, a)
        return self._prefix_match(prefix) or self._prefix_match(home)

    def _prefix_match(self, call: str) -> dict | None:
        """The entry for the longest prefix of *call* that cty.dat lists."""
        for n in range(len(call), 0, -1):
            entry = self._by_prefix.get(call[:n])
            if entry is not None:
                return dict(entry)
        return None


    def dxcc_entities(self) -> list:
        """The DXCC entities: every record but the WAE-only ones (*IG9, *GM/s, …)."""
        return [e for e in self.entities if not e["primary_prefix"].startswith("*")]


# ══════════════════════════════════════════════════════════════════════════════
#  cty.dat download
# ══════════════════════════════════════════════════════════════════════════════

def download_cty(path: Path) -> None:
    req = urllib.request.Request(
        CTY_DAT_URL, headers={"User-Agent": f"jtcon/{__version__}"}
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def prepare_cty(cty: CtyDat, cty_path: Path, log) -> None:
    """Load cty.dat into *cty*, downloading it first when it's missing or older
    than CTY_MAX_AGE_DAYS.  Problems are logged: entity lookup is then off."""
    stale = False
    if cty_path.exists():
        age_days = (time.time() - cty_path.stat().st_mtime) / 86400
        stale = age_days > CTY_MAX_AGE_DAYS
    if stale or not cty_path.exists():
        reason = f"older than {CTY_MAX_AGE_DAYS} days" if stale else "not found"
        log(f"[cty.dat] {reason} — downloading from {CTY_DAT_URL} …")
        try:
            download_cty(cty_path)
            log(f"[cty.dat] Saved to {cty_path}")
        except Exception as exc:
            if stale:
                log(f"[cty.dat] Download failed: {exc} — using cached copy")
            else:
                log(f"[cty.dat] Download failed: {exc} — entity lookup unavailable")
    if cty_path.exists():
        try:
            cty.load(cty_path)
            log(f"[cty.dat] Loaded {len(cty._prefixes)} prefixes"
                f" + {len(cty._exact)} exact callsigns")
        except Exception as exc:
            log(f"[cty.dat] Load error: {exc} — entity lookup unavailable")
    else:
        log("[cty.dat] File not found — entity lookup unavailable")
