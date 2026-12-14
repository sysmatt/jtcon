"""--list-missing: what each award rule still needs, from the logs on disk.

load_award_rules() reads the logs the way a run's startup does (ADIF files, the
saved QRZ logbook and LoTW QSLs, contacting neither); missing_report() compares each
award rule's full list with what's confirmed; format_report() writes it for
the terminal, and the report dict itself is the --json output.
"""

import json
import shutil
from datetime import datetime, timezone

from jtcon.core.adif import find_adif_paths
from jtcon.core.cty import CtyDat, prepare_cty
from jtcon.core.hamdat import HamdatLookup
from jtcon.core.inputs import AdifInput
from jtcon.core.lotw import LotwStore
from jtcon.core.qrz import QrzStore
from jtcon.core.wanted import CONFIRMED, MARKS, NEW, WORKED, AwardRule, build_rules
from jtcon.core.wanted.awards import FIVE_BANDS, FiveBandWasRule

STATES_RULES = ("was", "5bwas")


def load_award_rules(cfg, log) -> tuple:
    """(award rules rebuilt from the logbook, CtyDat, QSO count, sources read).
    Raises FileNotFoundError for a configured ADIF file that's missing."""
    rules = [r for r in build_rules(cfg.wanted) if isinstance(r, AwardRule)]
    cty = CtyDat()
    prepare_cty(cty, cfg.inputs.cty, log)

    hamdat = None
    if cfg.inputs.hamdat.exists():
        try:
            hamdat = HamdatLookup(cfg.inputs.hamdat)
        except Exception as exc:
            log(f"[hamdat] Could not open {cfg.inputs.hamdat}: {exc}")
    elif any(r.spec.rule in STATES_RULES for r in rules):
        log(f"[hamdat] Not found: {cfg.inputs.hamdat} — US states come only from"
            " the logged STATE field")

    paths = find_adif_paths(cfg.inputs.adif, log)
    store = None
    if cfg.inputs.qrz.enabled:
        store = QrzStore(cfg.inputs.qrz.dir, cfg.inputs.qrz.keep)
        if not store.files():
            log("[qrz] No saved QRZ logbook yet: run jtcon once to download it")
            store = None
    lotw = None
    if cfg.inputs.lotw.enabled:
        lotw = LotwStore(cfg.inputs.lotw.dir)
        if not lotw.files():
            log("[lotw] No saved LoTW QSLs yet: run jtcon once to download them")
            lotw = None
    sources = [str(p) for p in paths] + (["QRZ logbook (saved copy)"] if store else [])
    if lotw:
        sources.append(f"LoTW QSLs (saved copy: {lotw.summary()})")
    if not sources:
        log("[adif] No ADIF log found — everything is missing")

    try:
        logbook, _ = AdifInput(paths, cty, hamdat, log=log, qrz=store, lotw=lotw).load()
    finally:
        if hamdat:
            hamdat.close()
    for rule in rules:
        rule.rebuild(logbook)
    return rules, cty, len(logbook), sources


def _key_json(rule, key):
    if isinstance(rule, FiveBandWasRule):
        return {"key": f"{key[0]}/{key[1]}", "state": key[0], "band": key[1]}
    return {"key": key}


def rule_report(rule, cty) -> dict:
    """One award rule: its counts, and each key that isn't confirmed."""
    out = {"name": rule.name, "rule": rule.spec.rule, "label": rule.label,
           "confirm": sorted(rule.confirm)}
    universe = rule.universe(cty)
    if universe is None:
        return {**out, "skipped": "too many to list (32,400 grid squares)"}
    if not universe:
        return {**out, "skipped": "no cty.dat: the entity list is unknown"}
    missing, counts = [], {CONFIRMED: 0, WORKED: 0, NEW: 0}
    for key, name in universe.items():
        status = rule.status(key)
        counts[status] += 1
        if status != CONFIRMED:
            missing.append({**_key_json(rule, key), "name": name, "status": status})
    return {**out, "total": len(universe), "confirmed": counts[CONFIRMED],
            "unconfirmed": counts[WORKED], "new": counts[NEW], "missing": missing}


def missing_report(rules, cty, qsos: int, sources: list, skipped=()) -> dict:
    """The --json document.  *skipped*: the names of rules that aren't award rules."""
    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "qsos": qsos,
        "sources": sources,
        "rules": [rule_report(r, cty) for r in rules],
        "not_award_rules": list(skipped),
    }


# ── Text ──────────────────────────────────────────────────────────────────────

def _confirm_text(confirm: list) -> str:
    return "+".join(confirm) if confirm else "any QSO"


def _columns(items: list, width: int, indent: int = 4) -> list:
    """*items* in columns to fit *width*: short ones (states, zones) across
    then down, so they read in order; names down then across."""
    if not items:
        return []
    cell = max(len(i) for i in items) + 2
    ncols = max(1, (width - indent) // cell)
    nrows = -(-len(items) // ncols)
    if cell <= 8:
        rows = [items[i:i + ncols] for i in range(0, len(items), ncols)]
    else:
        rows = [[items[c * nrows + r] for c in range(ncols) if c * nrows + r < len(items)]
                for r in range(nrows)]
    return [" " * indent + "".join(i.ljust(cell) for i in row).rstrip() for row in rows]


def _five_band_grid(missing: list) -> list:
    """States down the side, bands across; only states with something missing."""
    status = {(m["state"], m["band"]): m["status"] for m in missing}
    states = sorted({m["state"] for m in missing})
    lines = ["        " + "".join(f"{b:<5}" for b in FIVE_BANDS).rstrip()]
    for s in states:
        cells = "".join(f"{MARKS[status.get((s, b), CONFIRMED)]:<4}" for b in FIVE_BANDS)
        lines.append(f"  {s:<5} {cells.rstrip()}")
    return lines


def _rule_text(r: dict, width: int) -> list:
    head = f"{r['label']}  (confirm: {_confirm_text(r['confirm'])})"
    if "skipped" in r:
        return [f"{head} — skipped: {r['skipped']}"]
    lines = [f"{head} — {r['confirmed']}/{r['total']} confirmed, "
             f"{r['unconfirmed']} unconfirmed, {r['new']} new"]
    if not r["missing"]:
        return lines + ["  Nothing missing"]
    if r["rule"] == "5bwas":
        return lines + _five_band_grid(r["missing"])
    for status, word in ((WORKED, "worked, unconfirmed"), (NEW, "new")):
        names = [m["name"] for m in r["missing"] if m["status"] == status]
        if r["rule"] == "dxcc":         # the prefix, then the entity's name
            keys = [m["key"] for m in r["missing"] if m["status"] == status]
            w = max(map(len, keys), default=0)
            names = [f"{k:<{w}} {n}" for k, n in zip(keys, names)]
        if names:
            lines.append(f"  {MARKS[status]} {word} ({len(names)}):")
            lines += _columns(names, width)
    return lines


def format_report(report: dict, width: int | None = None) -> str:
    width = width or shutil.get_terminal_size((80, 24)).columns
    lines = [f"{report['qsos']} QSOs from: {', '.join(report['sources']) or 'no logs'}"]
    for r in report["rules"]:
        lines += [""] + _rule_text(r, width)
    if not report["rules"]:
        lines += ["", "No award rules (dxcc, cqz, ituz, country, was, 5bwas, grid) to list"]
    if report["not_award_rules"]:
        lines += ["", f"Not listed (watch rules): {', '.join(report['not_award_rules'])}"]
    return "\n".join(lines) + "\n"


def run(cfg, log, as_json: bool = False) -> str:
    """The --list-missing output for *cfg*'s wanted rules."""
    rules, cty, qsos, sources = load_award_rules(cfg, log)
    skipped = [s.name for s in cfg.wanted if s.name not in {r.name for r in rules}]
    report = missing_report(rules, cty, qsos, sources, skipped)
    if as_json:
        return json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    return format_report(report)
