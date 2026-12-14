"""What each table column means, for the GUI's header tooltips and the
Textual front end's F1 help.  One place, so they never disagree."""

from jtcon.core.wanted import MARKS

COLUMN_HELP = {
    "idx":    "The station's number (00-99): type it at CMD> to answer it",
    "call":   "Callsign.  Red: an award rule wants it; yellow: a watchlist alone;"
              " magenta: heard outside a CQ.  In Decodes, green: worked on this band"
              " and mode; yellow: worked, but not here",
    "qso":    "Where it is in a QSO, from its latest message: 📣 calling CQ,"
              " 🤝 answering a CQ, 📶 sending reports, 👋 signing off.  A directed"
              " CQ shows who it's for: 📣DX (bold cyan) is CQ DX, 📣POTA, 📣NA …",
    "entity": "DXCC entity, from cty.dat",
    "cqz":    "CQ zone",
    "ituz":   "ITU zone",
    "ct":     "Continent",
    "st":     "US state, from the FCC database (hamdat).  Green: a state you've worked",
    "grid":   "Grid square it sent.  Green (Decodes): a grid you've worked",
    "db":     "Signal-to-noise ratio, dB",
    "seen":   "How long since it was last heard sending anything",
    "count":  "How many times it's been heard calling CQ since it entered the"
              " table.  A big number: it's been calling a while, nobody's working it",
    "days":   "Days since you last worked this call (empty: never)",
    "qrz":    "⭐ it has confirmed a QSO with you on QRZ (on this band, with 5BWAS on)",
    "lotw":   "🌎 it has confirmed a QSO with you on LoTW (on this band, with 5BWAS on)",
    "why":    "The rules that want it",
    "local":  "Local time it arrived",
    "time":   "UTC period of the decode",
    "dt":     "Time offset, seconds",
    "hz":     "Audio frequency, Hz",
    "mode":   "Mode",
    "msg":    "The message as decoded",
}

RULE_HELP = (f"{{label}} award: {MARKS['confirmed']} confirmed, {MARKS['worked']} worked"
             f" but not confirmed, {MARKS['new']} new.  The text is what this"
             " station would count for")


def column_help(key: str, label: str) -> str:
    """The tooltip for column *key* (label *label*)."""
    if key.startswith("rule:"):
        return RULE_HELP.format(label=label)
    return COLUMN_HELP.get(key, "")
