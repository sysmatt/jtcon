"""LoTW: download your QSLs, with their details, and keep a copy.

LoTW's report gives each QSL with the confirming station's location as its LoTW
station location says: the state (and county, grid, zones) LoTW credits for
WAS.  That's what jtcon reads LoTW for; QRZ's copy of a LoTW confirmation has
no such detail.  API: https://lotw.arrl.org/lotw-help/developer-query-qsos-qsls/

The copy is one file, rewritten after each refresh:

    lotw-qsls.adif     every QSL so far; its header holds APP_LoTW_LASTQSL,
                       the time of the newest, where the next refresh starts

The first refresh downloads every QSL; later ones only those since.
"""

import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from jtcon import __version__
from jtcon.core.adif import iter_records

LOTW_REPORT_URL = "https://lotw.arrl.org/lotwuser/lotwreport.adi"
LOTW_DATA_DIR   = Path.home() / ".local" / "share" / "jtcon" / "lotw"
QSL_FILE        = "lotw-qsls.adif"
ALL_QSLS        = "1900-01-01"      # qso_qslsince for a full download
_EOR_END_RE     = re.compile(r"<eor>\s*$", re.IGNORECASE)
_LASTQSL_RE     = re.compile(r"<app_lotw_lastqsl:(\d+)(?::[a-z])?>", re.IGNORECASE)
_EOH_RE         = re.compile(r"<eoh>", re.IGNORECASE)


# ══════════════════════════════════════════════════════════════════════════════
#  Login
# ══════════════════════════════════════════════════════════════════════════════

def resolve_login(lcfg) -> tuple:
    """(username, password): the config's, else LOTW_USERNAME and LOTW_PASSWORD
    from the environment; either may be None."""
    return (lcfg.username or os.environ.get("LOTW_USERNAME") or None,
            lcfg.password or os.environ.get("LOTW_PASSWORD") or None)


def password_file_warning(lcfg) -> str | None:
    """A warning when the config file holding the password is readable by others."""
    path = lcfg.password_file
    if not (lcfg.password and path):
        return None
    try:
        mode = path.stat().st_mode
    except OSError:
        return None
    if mode & 0o077:
        return (f"[lotw] Warning: {path} holds your LoTW password and other users can"
                f" read it; chmod 600 {path}")
    return None


# ══════════════════════════════════════════════════════════════════════════════
#  Client
# ══════════════════════════════════════════════════════════════════════════════

class LotwError(Exception):
    """LoTW answered with something that isn't a report."""


class LotwAuthError(LotwError):
    """LoTW refused the username or password."""


class LotwNetworkError(LotwError):
    """LoTW couldn't be reached, or answered with an HTTP error."""


def parse_report(body: str) -> tuple:
    """([raw record], APP_LoTW_LASTQSL or None) from a report.  A record cut
    short (no <EOR>) is dropped.  Raises LotwError for an answer that isn't a
    report: LoTW answers a wrong login with a web page."""
    eoh = _EOH_RE.search(body)
    if not eoh:
        text = re.sub(r"<[^>]+>", " ", body)
        if re.search(r"password|username|log ?in", text, re.IGNORECASE):
            raise LotwAuthError("LoTW refused the username or password")
        first = " ".join(text.split())[:80]
        raise LotwError(f"unexpected answer: {first or 'nothing'}")
    head = body[:eoh.start()]
    m = _LASTQSL_RE.search(head)
    last = head[m.end():m.end() + int(m.group(1))].strip() if m else None
    records = [raw for _, raw in iter_records(body) if _EOR_END_RE.search(raw)]
    return records, last or None


class LotwClient:
    def __init__(self, username: str, password: str, agent=None, url: str | None = None,
                 timeout: float = 300):
        self.username, self.password = username, password
        self.url, self.timeout = url or LOTW_REPORT_URL, timeout
        self.agent = agent or (lambda: f"jtcon/{__version__}")

    def qsls(self, since: str) -> tuple:
        """([raw record], APP_LoTW_LASTQSL) for the QSLs received since *since*
        (a date, or LoTW's own "2026-12-14 10:23:01"), with their details."""
        query = urllib.parse.urlencode({
            "login": self.username, "password": self.password, "qso_query": "1",
            "qso_qsl": "yes", "qso_qsldetail": "yes", "qso_qslsince": since})
        req = urllib.request.Request(f"{self.url}?{query}",
                                     headers={"User-Agent": self.agent()})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raise LotwNetworkError(f"HTTP {exc.code} {exc.reason}") from None
        except urllib.error.URLError as exc:
            raise LotwNetworkError(str(exc.reason)) from None
        except OSError as exc:           # timeouts, resets
            raise LotwNetworkError(str(exc) or type(exc).__name__) from None
        return parse_report(body)


# ══════════════════════════════════════════════════════════════════════════════
#  The saved copy
# ══════════════════════════════════════════════════════════════════════════════

def qsl_key(fields: dict) -> tuple:
    """One QSL: your call, the call worked, when, band and mode."""
    get = lambda k: fields.get(k, "").strip().upper()
    return (get("station_callsign") or get("app_lotw_owncall"), get("call"),
            get("qso_date"), get("time_on")[:4], get("band"), get("submode") or get("mode"))


def _header(last: str | None, when: datetime) -> str:
    stamp = when.strftime("%Y%m%d %H%M%S")
    lastqsl = f" <app_lotw_lastqsl:{len(last)}>{last}" if last else ""
    return (f"LoTW QSLs, saved by jtcon {__version__} at {when:%Y-%m-%d %H:%M:%S}Z\n"
            f"<adif_ver:5>3.1.4 <programid:5>jtcon"
            f" <programversion:{len(__version__)}>{__version__}"
            f" <created_timestamp:{len(stamp)}>{stamp}{lastqsl} <eoh>\n\n")


class LotwStore:
    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.path = self.dir / QSL_FILE

    def files(self) -> list:
        return [self.path] if self.path.exists() else []

    def read(self) -> tuple:
        """({qsl_key: (fields, raw)}, APP_LoTW_LASTQSL or None); empty if none saved."""
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return {}, None
        records, last = parse_report(text)
        out = {}
        for raw in records:
            fields = next((f for f, _ in iter_records(raw)), {})
            out[qsl_key(fields)] = (fields, raw)
        return out, last

    def records(self) -> list:
        """Every saved QSL's fields."""
        return [fields for fields, _ in self.read()[0].values()]

    def save(self, records: list, last: str | None) -> None:
        """Write *records* (raw ADIF) as the whole copy."""
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".part")
        text = _header(last, datetime.now(timezone.utc))
        text += "".join(raw.strip() + "\n" for raw in records)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def merge(self, records: list, last: str | None) -> list:
        """Add *records* to the copy; returns the fields of those it didn't have.
        The copy is rewritten even with none new, so its time says when LoTW was
        last asked."""
        have, old_last = self.read()
        new = []
        for raw in records:
            fields = next((f for f, _ in iter_records(raw)), {})
            key = qsl_key(fields)
            if key not in have:
                new.append(fields)
            have[key] = (fields, raw)
        self.save([raw for _, raw in have.values()], last or old_last)
        return new

    def summary(self, now: datetime | None = None) -> str | None:
        """"1500 QSLs, 2 days old"; None if none are saved."""
        try:
            mtime = datetime.fromtimestamp(self.path.stat().st_mtime, timezone.utc)
        except OSError:
            return None
        n = len(self.read()[0])
        age = ((now or datetime.now(timezone.utc)) - mtime).days
        when = "today" if age == 0 else "1 day old" if age == 1 else f"{age} days old"
        return f"{n} QSLs, {when}"

    def describe(self) -> str:
        summary = self.summary()
        return f"using {self.path.name} ({summary})" if summary else "no saved download yet"


# ══════════════════════════════════════════════════════════════════════════════
#  Sync (worker threads)
# ══════════════════════════════════════════════════════════════════════════════

NEW_QSLS_MAX = 20    # QSLs listed on one "[lotw] New QSLs:" line


def _new_qsls(items: list) -> str:
    """"[lotw] New QSLs: WM5S 10m (MS), VK3XY 20m, …" cut short after NEW_QSLS_MAX."""
    shown = []
    for f in items[:NEW_QSLS_MAX]:
        band = f.get("band", "").lower()
        state = f.get("state", "").upper()
        shown.append(f"{f.get('call', '?').upper()}{' ' + band if band else ''}"
                     f"{f' ({state})' if state else ''}")
    more = len(items) - len(shown)
    return "[lotw] New QSLs: " + ", ".join(shown) + (f" … and {more} more" if more else "")


class LotwSync:
    """Keeps the saved copy up to date.  refresh() runs in a worker thread and
    reports through *log*; only one runs at a time."""

    def __init__(self, client: LotwClient, store: LotwStore, log):
        self.client, self.store, self.log = client, store, log
        self._lock = threading.Lock()

    def refresh(self, full: bool = False, quiet: bool = True) -> None:
        """Every QSL if forced or none are saved yet; otherwise those since the
        newest saved one."""
        if not self._lock.acquire(blocking=False):
            self.log("[lotw] A refresh is already running.")
            return
        try:
            _, last = self.store.read()
            if full or not self.store.files():
                self.log("[lotw] Downloading all your QSLs (LoTW can take a minute) …")
                records, last = self.client.qsls(ALL_QSLS)
                self.store.save(records, last)
                self.log(f"[lotw] Full download: {len(records)} QSLs saved to"
                         f" {self.store.path.name}")
                return
            records, new_last = self.client.qsls(last or ALL_QSLS)
            new = self.store.merge(records, new_last)
            if new:
                self.log(f"[lotw] {len(new)} new QSL{'s' * (len(new) != 1)}")
                self.log(_new_qsls(new))
            elif not quiet:
                self.log("[lotw] No new QSLs.")
        except LotwAuthError as exc:
            self.log(f"[lotw] {exc} — check username and password in [inputs.lotw]")
        except LotwNetworkError as exc:
            self.log(f"[lotw] Can't reach LoTW: {exc} — {self.store.describe()}")
        except LotwError as exc:
            self.log(f"[lotw] Refresh failed: {exc}")
        except OSError as exc:
            self.log(f"[lotw] Can't write to {self.store.dir}: {exc}")
        finally:
            self._lock.release()

    def describe(self) -> str:
        return self.store.describe()
