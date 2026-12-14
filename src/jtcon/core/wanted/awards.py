"""Award rules: is this entity / zone / state / grid new, worked, or confirmed?

Each rule maps a spot to one key (an entity prefix, a zone, a state on a band)
and each QSO to the keys it counts toward.  A key is CONFIRMED when a QSO for it
has one of the rule's confirm sources (or any QSO, with confirm = []).
"""

from jtcon.core.bands import _5BWAS_BANDS, _BANDS, _WAS_STATES, was_state
from jtcon.core.wanted.base import CONFIRMED, NEW, WORKED, Hit, WantedRule


# The 5BWAS bands, longest wavelength first.
FIVE_BANDS = tuple(b for _, _, b in _BANDS if b in _5BWAS_BANDS)


class AwardRule(WantedRule):
    kind = "award"
    needs_logbook = True
    value_width = 2      # width of the value in the status column; 0: the mark only

    def __init__(self, spec):
        super().__init__(spec)
        self.confirm = set(spec.settings["confirm"])
        self.worked: set = set()
        self.confirmed: set = set()

    def spot_key(self, spot):
        raise NotImplementedError

    def qso_keys(self, qso) -> tuple:
        raise NotImplementedError

    def detail(self, key, spot) -> str:
        return str(key)

    def value(self, key, spot) -> str:
        """The short value shown in the status column."""
        return self.detail(key, spot)

    def _index(self, qso, worked: set, confirmed: set) -> None:
        keys = [k for k in self.qso_keys(qso) if k is not None and k != ""]
        worked.update(keys)
        if not self.confirm or self.confirm & self.confirmations(qso):
            confirmed.update(keys)

    def confirmations(self, qso) -> set:
        """The confirmations that count for this award."""
        return qso.confirmations

    def rebuild(self, logbook) -> None:
        worked, confirmed = set(), set()
        for q in logbook.qsos:
            self._index(q, worked, confirmed)
        self.worked, self.confirmed = worked, confirmed

    def add(self, qso) -> None:
        self._index(qso, self.worked, self.confirmed)

    def newly_confirmed(self, before: set, logbook) -> list:
        """What is confirmed now but wasn't in *before*, as shown to the
        operator ("VK", "TX/20m").  Nothing for a rule where worked is enough."""
        if not self.confirm:
            return []
        return [self.key_text(k) for k in sorted(self._new_keys(before, logbook))]

    def _new_keys(self, before: set, logbook) -> set:
        return self.confirmed - before

    def key_text(self, key) -> str:
        return str(key)

    def universe(self, cty) -> dict | None:
        """Every key the award needs, in the order to list them, each with the
        name to show it by; None when there are too many to list (grid)."""
        return None

    def status(self, key) -> str:
        return (CONFIRMED if key in self.confirmed else
                WORKED if key in self.worked else NEW)

    def evaluate(self, spot) -> list:
        key = self.spot_key(spot)
        if key is None or key == "":
            return []
        value = self.value(key, spot) if self.value_width else ""
        return [Hit(self.label, self.detail(key, spot), self.status(key), value)]

    def worked_recently(self, hit, spot, qsos, since) -> bool:
        """Only a recent QSO that counts toward this same key: a station worked
        on 20m doesn't hide a 5BWAS hit on 40m."""
        key = self.spot_key(spot)
        return any(q.date and q.date >= since and key in self.qso_keys(q) for q in qsos)


class DxccRule(AwardRule):
    value_width = 5

    def spot_key(self, spot):
        # The DXCC entity: a WAE-only one (*IG9, African Italy) counts as its parent.
        e = spot.entity
        return (e.get("dxcc") or e.get("primary_prefix") or "").upper() or None

    def qso_keys(self, q):
        return (q.dxcc,)

    def universe(self, cty):
        return {e["primary_prefix"].upper(): e["country"]
                for e in sorted(cty.dxcc_entities(), key=lambda e: e["primary_prefix"])}


class CqzRule(AwardRule):
    def spot_key(self, spot):
        z = spot.entity.get("cq_zone")
        return z if isinstance(z, int) else None

    def qso_keys(self, q):
        return (q.cqz,)

    def universe(self, cty):
        return {z: str(z) for z in range(1, 41)}


class ItuzRule(AwardRule):
    def spot_key(self, spot):
        z = spot.entity.get("itu_zone")
        return z if isinstance(z, int) else None

    def qso_keys(self, q):
        return (q.ituz,)

    def universe(self, cty):
        return {z: str(z) for z in range(1, 91)}


class CountryRule(AwardRule):
    value_width = 0      # the entity column already shows the name

    def spot_key(self, spot):
        return (spot.entity.get("entity") or "").upper() or None

    def qso_keys(self, q):
        # cty.dat's name, and the COUNTRY field as logged if it differs.
        return (q.country, q.log_country)

    def detail(self, key, spot):
        return spot.entity.get("entity") or key

    def universe(self, cty):
        # Every cty.dat entity, WAE ones too: a spot's country is cty.dat's name.
        return {e["country"].upper(): e["country"]
                for e in sorted(cty.entities, key=lambda e: e["country"].upper())}

    def _new_keys(self, before, logbook):
        # Only cty.dat's names: a log's own COUNTRY spelling is the same country.
        names = {q.country for q in logbook.qsos}
        return {k for k in self.confirmed - before if k in names}


def _was_confirmations(q) -> set:
    """LoTW credits WAS only with a state in the confirming station's LoTW
    location: a LoTW download's QSL without one doesn't count."""
    return q.confirmations - {"lotw"} if q.lotw_state == "" else q.confirmations


class WasRule(AwardRule):
    confirmations = staticmethod(_was_confirmations)
    def spot_key(self, spot):
        return was_state(spot.state)

    def qso_keys(self, q):
        state = was_state(q.state)
        return (state,) if state else ()

    def universe(self, cty):
        return {s: s for s in sorted(_WAS_STATES)}


class FiveBandWasRule(AwardRule):
    """5-Band WAS: the spot's state on the current band."""
    confirmations = staticmethod(_was_confirmations)

    def spot_key(self, spot):
        state = was_state(spot.state)
        if state and spot.band in _5BWAS_BANDS:
            return (state, spot.band)
        return None

    def qso_keys(self, q):
        state = was_state(q.state)
        if state and q.band in _5BWAS_BANDS:
            return ((state, q.band),)
        return ()

    def detail(self, key, spot):
        return f"{key[0]}/{key[1]}"

    def key_text(self, key):
        return f"{key[0]}/{key[1]}"

    def universe(self, cty):
        return {(s, b): f"{s}/{b}" for s in sorted(_WAS_STATES) for b in FIVE_BANDS}

    def value(self, key, spot):
        return key[0]


class GridRule(AwardRule):
    """4-character grid squares."""
    value_width = 0      # the grid column already shows it

    def spot_key(self, spot):
        return spot.grid[:4].upper() if spot.grid else None

    def qso_keys(self, q):
        return (q.grid,)
