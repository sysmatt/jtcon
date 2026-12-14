"""The Logbook: QSO records from every source, normalized, with duplicates merged.

Each source (an ADIF file, a QSO Logged message from WSJT-X) gives QSO records.
The same contact often appears in several sources, e.g. the WSJT-X log and a QRZ
download; those records are merged into one, and its confirmations are the union
of what each source says.
"""

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone

from jtcon.core.bands import CALL_AREAS, US_ENTITIES, _freq_to_band

_Date, _Time = date, time


# Confirmation source -> (ADIF field, value meaning confirmed).
CONFIRMATIONS = {
    "lotw": ("lotw_qsl_rcvd", "Y"),
    "qrz":  ("app_qrzlog_status", "C"),
    "eqsl": ("eqsl_qsl_rcvd", "Y"),
    "card": ("qsl_rcvd", "Y"),
}

# Records from different sources are the same QSO when call, band and mode agree
# and their start times are within this window (or either has no time, same day).
MATCH_WINDOW = timedelta(minutes=15)


@dataclass
class QSO:
    call:          str
    # "date" and "time" name both a field and its type: a field's default is
    # assigned before its annotation is evaluated, so the types need other names.
    date:          _Date | None = None   # UTC
    time:          _Time | None = None   # UTC, time on
    band:          str = ""             # ADIF band, lower case: "20m"
    mode:          str = ""             # submode if logged, else mode: "FT4", "FT8"
    grid:          str = ""             # 4 characters
    dxcc:          str = ""             # the DXCC entity's cty.dat prefix (IG9: I)
    country:       str = ""             # cty.dat country, upper case
    log_country:   str = ""             # COUNTRY as logged, upper case
    cqz:           int | None = None    # as logged, else from cty.dat
    ituz:          int | None = None
    state:         str = ""             # US stations: see _us_state
    confirmations: set = field(default_factory=set)   # see CONFIRMATIONS
    sources:       set = field(default_factory=set)   # file names, "wsjt-x", "lotw"
    # The state LoTW credits, from a LoTW download's QSL: None without one; ""
    # when the confirming station's LoTW location has no US state.
    lotw_state:    str | None = None
    # A LoTW QSL's fields that win in a merge: the entity and zones LoTW gave.
    lotw_wins:     tuple = ()

    def start(self) -> datetime | None:
        if self.date is None or self.time is None:
            return None
        return datetime.combine(self.date, self.time)


def _int(value: str) -> int | None:
    try:
        return int(value)
    except ValueError:
        return None


def _parse_date(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y%m%d").date() if len(value) == 8 else None
    except ValueError:
        return None


def _parse_time(value: str) -> time | None:
    fmt = {4: "%H%M", 6: "%H%M%S"}.get(len(value))
    try:
        return datetime.strptime(value, fmt).time() if fmt else None
    except ValueError:
        return None


def _locate(q: QSO, info: dict | None, hamdat, cnty: str = "") -> QSO:
    """Fill the entity fields from cty.dat's *info*, and the US state (see _us_state)."""
    if info:
        q.dxcc    = info.get("dxcc") or info["primary_prefix"].upper()
        q.country = info["country"].upper()
        q.ituz    = q.ituz if q.ituz is not None else info.get("ituz")
    q.state = _us_state(q, hamdat, cnty)
    return q


_PORTABLE_AREA = re.compile(r"/(\d)$")     # W1AW/4: operating from call area 4


def _us_state(q: QSO, hamdat, cnty: str) -> str:
    """
    The station's state, for a US station (K, KL, KH6); "" for any other, whose
    STATE is a province or the like (Trento is TN, Western Australia WA).

    The FCC's address (hamdat) comes first, then the state in CNTY ("MS,Lauderdale"),
    then STATE as logged.  A QRZ download's STATE is often wrong where its
    CNTY is right, and gives a portable its home state: W1AW/4 as CT.  So a
    portable call /N gets no state unless it's one of call area N's.
    """
    if q.dxcc and q.dxcc not in US_ENTITIES:
        return ""
    state = ((hamdat.state(q.call) if hamdat and q.call else None)
             or cnty.split(",")[0].strip().upper() or q.state)
    area = _PORTABLE_AREA.search(q.call) if q.dxcc == "K" else None
    if area and state not in CALL_AREAS[area.group(1)]:
        return ""
    return state


def qso_from_adif(rec: dict, cty, hamdat, source: str) -> QSO:
    """A QSO from one parse_adif() record."""
    def get(*names):
        for name in names:
            value = rec.get(name, "").strip()
            if value:
                return value
        return ""

    call = get("call").upper()
    info = cty.lookup(call) if call else None
    cqz_raw = get("cqz", "cq_zone")
    cqz = _int(cqz_raw)
    if not cqz_raw and info:
        cqz = info["cqz"]
    q = QSO(
        call=call,
        date=_parse_date(get("qso_date")),
        time=_parse_time(get("time_on")),
        band=get("band").lower(),
        # FT4, FST4, Q65 etc. are logged as MODE=MFSK with a SUBMODE.
        mode=get("submode", "mode").upper(),
        grid=get("gridsquare").upper()[:4],
        log_country=get("country", "entity").upper(),
        cqz=cqz,
        ituz=_int(get("ituz", "itu_zone")),
        state=get("state").upper(),        # see _us_state
        confirmations={src for src, (name, yes) in CONFIRMATIONS.items()
                       if get(name).upper() == yes},
        sources={source},
    )
    return _locate(q, info, hamdat, get("cnty"))


def qso_from_logged(msg, cty, hamdat) -> QSO:
    """A QSO from WSJT-X's QSO Logged message, before it reaches any file."""
    when = msg.time_on or msg.time_off
    if when is not None and when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    call = msg.dx_call.strip().upper()
    info = cty.lookup(call) if call else None
    q = QSO(
        call=call,
        date=when.date() if when else None,
        time=when.time().replace(microsecond=0) if when else None,
        band=_freq_to_band(msg.tx_freq) or "",
        mode=msg.mode.strip().upper(),
        grid=msg.dx_grid.strip().upper()[:4],
        cqz=info["cqz"] if info else None,
        sources={"wsjt-x"},
    )
    return _locate(q, info, hamdat)


def qso_from_lotw(rec: dict, cty) -> QSO:
    """A QSO from one QSL in a LoTW download, confirmed by LoTW, with what
    LoTW credits: the confirming station's entity (DXCC, by its ADIF number
    through cty.csv), zones and state (see QSO.lotw_state)."""
    plain = {k: v for k, v in rec.items()
             if k not in ("state", "cnty", "qsl_rcvd", "lotw_qsl_rcvd", "eqsl_qsl_rcvd",
                          "app_qrzlog_status")}
    q = qso_from_adif(plain, cty, None, "lotw")
    q.confirmations = {"lotw"}
    wins = []
    dxcc = cty.by_adif.get(_int(rec.get("dxcc", "").strip() or "x"))
    entity = cty.entity(dxcc) if dxcc else None
    if entity:                          # TO3E: Martinique, where cty.dat says France
        q.dxcc, q.country = dxcc, entity["country"].upper()
        wins += ["dxcc", "country"]
    wins += [k for k in ("cqz", "ituz") if rec.get(k, "").strip().isdigit()]
    us = not q.dxcc or q.dxcc in US_ENTITIES
    q.state = q.lotw_state = rec.get("state", "").strip().upper() if us else ""
    q.lotw_wins = tuple(wins)
    return q


def _same_qso(a: QSO, b: QSO) -> bool:
    if a.sources & b.sources:
        return False            # one source logging a call twice: two QSOs
    sa, sb = a.start(), b.start()
    if sa is None or sb is None:
        return a.date == b.date
    return abs(sa - sb) <= MATCH_WINDOW


_FILLABLE = ("time", "grid", "dxcc", "country", "log_country", "cqz", "ituz", "state")


class Logbook:
    """Every QSO from every source, one record per contact."""

    def __init__(self, qsos=()):
        self.qsos: list = []
        self.merged = 0           # records that turned out to be duplicates
        self.unsaved = 0          # logged in WSJT-X, not yet found in any file
        self.by_call: dict = {}   # call -> [QSO]
        self._by_key: dict = {}   # (call, band, mode) -> [QSO]
        for q in qsos:
            self.add(q)

    def __len__(self) -> int:
        return len(self.qsos)

    def add(self, qso: QSO) -> QSO:
        """Add *qso*, merging it into an existing record for the same contact.
        Returns the record it ended up in.  *qso* itself is never modified."""
        if qso.call:
            key = (qso.call, qso.band, qso.mode)
            for rec in self._by_key.get(key, ()):
                if _same_qso(rec, qso):
                    rec.confirmations |= qso.confirmations
                    rec.sources |= qso.sources
                    for name in _FILLABLE:
                        if getattr(rec, name) in ("", None):
                            setattr(rec, name, getattr(qso, name))
                    for name in qso.lotw_wins:         # LoTW's entity and zones win
                        setattr(rec, name, getattr(qso, name))
                    if qso.lotw_state is not None:     # LoTW's state wins
                        rec.lotw_state = qso.lotw_state
                        rec.state = qso.lotw_state or rec.state
                    self.merged += 1
                    return rec
        rec = replace(qso, confirmations=set(qso.confirmations), sources=set(qso.sources))
        self.qsos.append(rec)
        if rec.call:
            self._by_key.setdefault((rec.call, rec.band, rec.mode), []).append(rec)
            self.by_call.setdefault(rec.call, []).append(rec)
        return rec
