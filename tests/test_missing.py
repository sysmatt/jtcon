"""--list-missing: each award rule's full list, the report, and the command line."""

import json

import pytest

import jtcon.cli
import jtcon.core.adif
from jtcon.core.missing import format_report, missing_report, rule_report
from jtcon.core.wanted import CONFIRMED, NEW, WORKED, build_rules

from conftest import CTY_PATH, LOG_PATH, make_config, setup_rules
from test_wanted import spec


def rules_for(load_log, *specs):
    logbook, _ = load_log()
    return setup_rules(build_rules(specs), logbook)


def test_each_award_rule_lists_its_whole_award(cty):
    sizes = {r.spec.rule: len(r.universe(cty)) for r in build_rules(
        [spec(k) for k in ("was", "5bwas", "cqz", "ituz", "dxcc", "country")])}
    assert sizes == {"was": 50, "5bwas": 250, "cqz": 40, "ituz": 90,
                     "dxcc": 340, "country": 346}
    assert build_rules([spec("grid")])[0].universe(cty) is None


def test_dxcc_leaves_out_the_wae_only_entities(cty):
    dxcc = build_rules([spec("dxcc")])[0].universe(cty)
    assert dxcc["VK"] == "Australia" and "*IG9" not in dxcc and "IG9" not in dxcc
    assert list(dxcc) == sorted(dxcc)


def test_a_wae_qso_ticks_off_its_dxcc_parent(cty):
    from jtcon.core.logbook import Logbook, qso_from_adif
    rec = {"call": "IT9XYZ", "band": "20m", "mode": "FT8", "qso_date": "20250101",
           "lotw_qsl_rcvd": "Y"}
    (dxcc,) = setup_rules(build_rules([spec("dxcc")]),
                          Logbook([qso_from_adif(rec, cty, None, "log")]))
    assert dxcc.status("I") == CONFIRMED
    assert "I" not in {m["key"] for m in rule_report(dxcc, cty)["missing"]}


def test_5bwas_goes_state_by_state_longest_band_first(cty):
    keys = list(build_rules([spec("5bwas")])[0].universe(cty))
    assert keys[:5] == [("AK", b) for b in ("80m", "40m", "20m", "15m", "10m")]


def test_a_rule_report_splits_unconfirmed_from_new(cty, load_log):
    # The log: MA 20m confirmed (LoTW), NJ 40m and TX 20m worked, IL 15m confirmed.
    was, five = rules_for(load_log, spec("was"), spec("5bwas"))
    r = rule_report(was, cty)
    assert (r["total"], r["confirmed"], r["unconfirmed"], r["new"]) == (50, 2, 2, 46)
    status = {m["key"]: m["status"] for m in r["missing"]}
    assert status["NJ"] == status["TX"] == WORKED and status["AK"] == NEW
    assert "MA" not in status and "IL" not in status

    r = rule_report(five, cty)
    assert (r["confirmed"], r["unconfirmed"], r["new"]) == (2, 2, 246)   # NJ/40m, TX/20m
    nj = [m for m in r["missing"] if m["state"] == "NJ"]
    assert {m["band"]: m["status"] for m in nj}["40m"] == WORKED
    assert nj[0] == {"key": "NJ/80m", "state": "NJ", "band": "80m", "name": "NJ/80m",
                     "status": NEW}


def test_the_rules_own_confirm_sources_decide(cty, load_log):
    lotw, worked = rules_for(load_log, spec("was"), spec("was", "WAS-W", confirm=[]))
    assert rule_report(lotw, cty)["confirmed"] == 2
    r = rule_report(worked, cty)
    assert (r["confirmed"], r["unconfirmed"], r["confirm"]) == (4, 0, [])


def test_grid_is_skipped_and_without_cty_dat_dxcc_is_too(cty, load_log):
    from jtcon.core.cty import CtyDat
    grid, dxcc = rules_for(load_log, spec("grid"), spec("dxcc"))
    assert rule_report(grid, cty)["skipped"].startswith("too many to list")
    assert "skipped" in rule_report(dxcc, CtyDat())


def test_the_text_report(cty, load_log):
    rules = rules_for(load_log, spec("5bwas"), spec("cqz"), spec("dxcc"))
    report = missing_report(rules, cty, 9, ["log.adi"], ["pota"])
    text = format_report(report, width=60)
    assert text.startswith("9 QSOs from: log.adi\n")
    assert "5BWAS  (confirm: lotw) — 2/250 confirmed, 2 unconfirmed, 246 new" in text
    assert "        80m  40m  20m  15m  10m\n  AK    ❌   ❌   ❌   ❌   ❌\n" in text
    assert "  MA    ❌   ❌   ✅   ❌   ❌\n" in text
    assert "  NJ    ❌   ❓   ❌   ❌   ❌\n" in text
    assert "  ❓ worked, unconfirmed (" in text and "  ❌ new (" in text
    assert "    VK    Australia" in text or "VK     Australia" in text
    assert text.endswith("Not listed (watch rules): pota\n")


def test_nothing_missing_says_so(cty, load_log):
    (was,) = rules_for(load_log, spec("was"))
    was.confirmed = set(was.universe(cty))
    text = format_report(missing_report([was], cty, 0, [], []))
    assert "50/50 confirmed" in text and "  Nothing missing" in text


# ── The command line ──────────────────────────────────────────────────────────

@pytest.fixture
def offline(monkeypatch):
    """No auto-discovered WSJT-X log (conftest stops cty.dat downloads)."""
    monkeypatch.setattr(jtcon.core.adif, "WSJT_LOG_SEARCH_PATHS", [])


def _config(tmp_path, adif=(str(LOG_PATH),)) -> str:
    path = tmp_path / "config.toml"
    path.write_text(f'[inputs]\ncty = "{CTY_PATH}"\nhamdat = "{tmp_path / "none.db"}"\n'
                    f'adif = {json.dumps(list(adif))}\n', encoding="utf-8")
    return str(path)


def _main(*argv):
    with pytest.raises(SystemExit) as exit:
        jtcon.cli.main(list(argv))
    return exit.value.code


def test_list_missing_prints_the_report(tmp_path, offline, capsys):
    assert _main("--config", _config(tmp_path), "--list-missing", "--wanted", "was,pota") == 0
    out, err = capsys.readouterr()
    assert out.startswith("9 QSOs from: ")
    assert "WAS  (confirm: lotw) — 1/50 confirmed" in out      # no hamdat: states as logged
    assert "Not listed (watch rules): pota" in out
    assert "[hamdat] Not found:" in err


def test_list_missing_json(tmp_path, offline, capsys):
    assert _main("--config", _config(tmp_path), "--list-missing", "--json",
                 "--wanted", "dxcc,grid") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["qsos"] == 9 and report["sources"] == [str(LOG_PATH)]
    dxcc, grid = report["rules"]
    assert dxcc["label"] == "DXCC" and dxcc["total"] == 340
    assert {"key": "VK", "name": "Australia", "status": NEW} in dxcc["missing"]
    assert grid["skipped"].startswith("too many")
    assert CONFIRMED not in {m["status"] for m in dxcc["missing"]}


def test_list_missing_with_a_missing_log(tmp_path, offline, capsys):
    config = _config(tmp_path, adif=[str(tmp_path / "gone.adi")])
    assert _main("--config", config, "--list-missing") == 1
    assert "ADIF file not found" in capsys.readouterr().err


def test_json_needs_list_missing(capsys):
    assert _main("--json") == 2
    assert "--json goes with --list-missing" in capsys.readouterr().err
