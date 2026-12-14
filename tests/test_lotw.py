"""LoTW: the report parser and client against a fake LoTW, the saved copy, the
sync, the config, and how a QSL's state feeds WAS.  Nothing here reaches the
real LoTW (see conftest's no_real_lotw)."""

import asyncio
import http.server
import os
import threading
import urllib.parse

import pytest

import jtcon.core.lotw as lotw
from jtcon.core.adif import iter_records
from jtcon.config import ConfigError, WantedSpec, load_config, profile_from_config, show_config
from jtcon.core.cty import CtyDat
from jtcon.core.engine import Engine
from jtcon.core.events import LogLine
from jtcon.core.inputs import AdifInput
from jtcon.core.logbook import Logbook, qso_from_adif, qso_from_lotw
from jtcon.core.lotw import (LotwAuthError, LotwClient, LotwError, LotwNetworkError,
                             LotwStore, LotwSync, parse_report, password_file_warning)
from jtcon.core.wanted import CONFIRMED, NEW, WORKED, build_rules

from conftest import CTY_PATH, FakeSock, make_config

USER, PASSWORD = "N0CALL", "s3cret!&pw"


# ══════════════════════════════════════════════════════════════════════════════
#  A fake LoTW
# ══════════════════════════════════════════════════════════════════════════════

def qsl(call, band="20M", state="", date="20261111", time="153000", rdate="20261112",
        mode="FT8", **extra) -> str:
    """One QSL as LoTW's report writes it: a comment after some values."""
    fields = {"APP_LoTW_OWNCALL": USER, "STATION_CALLSIGN": USER, "CALL": call,
              "BAND": band, "MODE": mode, "APP_LoTW_MODEGROUP": "DATA",
              "QSO_DATE": date, "TIME_ON": time, "QSL_RCVD": "Y", "QSLRDATE": rdate, **extra}
    if state:
        fields["STATE"] = state
    out = []
    for k, v in fields.items():
        note = " // Mississippi" if (k, v) == ("STATE", "MS") else ""
        out.append(f"<{k}:{len(v)}>{v}{note}")
    return "\n".join(out) + "\n<eor>\n"


def report(records, last="2026-12-14 10:23:01") -> str:
    return ("ARRL Logbook of the World Status Report\nGenerated at 2026-12-14 10:30:00\n"
            f"for {USER.lower()}\nQuery:\n    QSL ONLY: YES\n\n<PROGRAMID:4>LoTW\n\n"
            + (f"<APP_LoTW_LASTQSL:{len(last)}>{last}\n\n" if last else "")
            + f"<APP_LoTW_NUMREC:{len(str(len(records)))}>{len(records)}\n\n<eoh>\n"
            + "".join(records) + "<APP_LoTW_EOF>\n")


LOGIN_PAGE = ("<html><body><h1>Logbook of the World</h1><p>Username/password incorrect"
              "</p><form>Login: <input name=login></form></body></html>")


class FakeLotw:
    """QSLs as (QSLRDATE as "YYYY-MM-DD HH:MM:SS", raw record)."""

    def __init__(self):
        self.qsls: list = []
        self.requests: list = []           # the query parameters of each request
        self.down = False
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/lotwreport.adi"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, when, call, **kw) -> None:
        self.qsls.append((when, qsl(call, **kw)))

    def answer(self, params: dict) -> str:
        if (params.get("login"), params.get("password")) != (USER, PASSWORD):
            return LOGIN_PAGE
        since = params["qso_qslsince"]
        found = sorted(q for q in self.qsls if q[0] >= since)
        return report([raw for _, raw in found], max((w for w, _ in found), default=None))

    def _handler(self):
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                params = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
                fake.requests.append(params)
                if fake.down:
                    self.send_error(503)
                    return
                data = fake.answer(params).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        return Handler

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake(monkeypatch):
    f = FakeLotw()
    monkeypatch.setattr(lotw, "LOTW_REPORT_URL", f.url)
    yield f
    f.close()


class Log(list):
    def __call__(self, text, **_):
        self.append(text)


# ══════════════════════════════════════════════════════════════════════════════
#  Report and client
# ══════════════════════════════════════════════════════════════════════════════

def test_parse_report_reads_records_and_the_newest_qsl_time():
    records, last = parse_report(report([qsl("WM5S", state="MS"), qsl("VK3XY")]))
    assert last == "2026-12-14 10:23:01" and len(records) == 2
    assert "<STATE:2>MS // Mississippi" in records[0]
    cut = report([qsl("WM5S")]).replace("<APP_LoTW_EOF>\n", "") + "<CALL:4>K1AA <BAND:3>20M"
    assert len(parse_report(cut)[0]) == 1                  # the record cut short is dropped
    assert parse_report(report([], last=None)) == ([], None)


def test_parse_report_refuses_what_isnt_a_report():
    with pytest.raises(LotwAuthError, match="refused the username or password"):
        parse_report(LOGIN_PAGE)
    with pytest.raises(LotwError, match="unexpected answer: Service Unavailable"):
        parse_report("<html><body>Service Unavailable</body></html>")


def test_the_client_asks_for_qsls_with_their_details(fake):
    fake.add("2026-11-12 08:00:00", "WM5S", state="MS")
    fake.add("2026-12-01 09:00:00", "VK3XY")
    client = LotwClient(USER, PASSWORD)
    records, last = client.qsls("2026-11-20")
    assert len(records) == 1 and "VK3XY" in records[0] and last == "2026-12-01 09:00:00"
    assert fake.requests[-1] == {"login": USER, "password": PASSWORD, "qso_query": "1",
                                 "qso_qsl": "yes", "qso_qsldetail": "yes",
                                 "qso_qslsince": "2026-11-20"}
    with pytest.raises(LotwAuthError):
        LotwClient(USER, "wrong").qsls("1900-01-01")
    fake.down = True
    with pytest.raises(LotwNetworkError, match="HTTP 503"):
        client.qsls("1900-01-01")


# ══════════════════════════════════════════════════════════════════════════════
#  Saved copy and sync
# ══════════════════════════════════════════════════════════════════════════════

def test_the_store_merges_without_repeats_and_keeps_the_newest_time(tmp_path):
    store = LotwStore(tmp_path / "lotw")
    assert store.read() == ({}, None) and store.files() == []
    store.save([qsl("WM5S", state="MS")], "2026-11-12 08:00:00")
    new = store.merge([qsl("WM5S", state="MS"), qsl("VK3XY")], "2026-12-01 09:00:00")
    assert [f["call"] for f in new] == ["VK3XY"]
    records, last = store.read()
    assert len(records) == 2 and last == "2026-12-01 09:00:00"
    assert store.merge([], None) == [] and store.read()[1] == "2026-12-01 09:00:00"
    assert store.describe().startswith("using lotw-qsls.adif (2 QSLs, today)")


def test_sync_downloads_everything_once_then_what_is_new(fake, tmp_path):
    fake.add("2026-11-12 08:00:00", "WM5S", state="MS", band="10M")
    log = Log()
    sync = LotwSync(LotwClient(USER, PASSWORD), LotwStore(tmp_path / "lotw"), log)
    sync.refresh()
    assert fake.requests[-1]["qso_qslsince"] == "1900-01-01"
    assert log[-1] == "[lotw] Full download: 1 QSLs saved to lotw-qsls.adif"
    sync.refresh(quiet=False)
    assert fake.requests[-1]["qso_qslsince"] == "2026-11-12 08:00:00"
    assert log[-1] == "[lotw] No new QSLs."
    fake.add("2026-12-01 09:00:00", "VK3XY")
    sync.refresh()
    assert log[-2:] == ["[lotw] 1 new QSL", "[lotw] New QSLs: VK3XY 20m"]
    fake.add("2026-12-02 09:00:00", "W0OVX", state="ND", band="40M")
    sync.refresh(full=True)
    assert fake.requests[-1]["qso_qslsince"] == "1900-01-01"
    assert log[-1] == "[lotw] Full download: 3 QSLs saved to lotw-qsls.adif"


def test_sync_reports_failures_and_keeps_the_copy(fake, tmp_path):
    store = LotwStore(tmp_path / "lotw")
    store.save([qsl("WM5S")], "2026-11-12 08:00:00")
    log = Log()
    LotwSync(LotwClient(USER, "wrong"), store, log).refresh()
    assert log[-1] == ("[lotw] LoTW refused the username or password — check username and"
                       " password in [inputs.lotw]")
    fake.down = True
    LotwSync(LotwClient(USER, PASSWORD), store, log).refresh()
    assert log[-1].startswith("[lotw] Can't reach LoTW: HTTP 503 Service Unavailable — using"
                              " lotw-qsls.adif (1 QSLs, today)")
    assert len(store.read()[0]) == 1


# ══════════════════════════════════════════════════════════════════════════════
#  QSLs in the logbook, and WAS
# ══════════════════════════════════════════════════════════════════════════════

def fields(raw: str) -> dict:
    """One QSL's fields, as the saved copy gives them."""
    return next(f for f, _ in iter_records(raw))


def test_a_qsl_is_a_lotw_confirmed_qso_in_lotws_state(cty):
    q = qso_from_lotw(fields(qsl("WM5S", state="MS", band="10M")), cty)
    assert (q.call, q.band, q.mode, q.state, q.lotw_state) == ("WM5S", "10m", "FT8", "MS", "MS")
    assert q.confirmations == {"lotw"} and q.sources == {"lotw"}
    assert qso_from_lotw(fields(qsl("WF2A")), cty).lotw_state == ""        # no state given
    assert qso_from_lotw(fields(qsl("VE3ABC", state="ON")), cty).state == ""


def _was(*qsos, rule="was"):
    r = build_rules([WantedSpec(rule, rule, {"confirm": ["lotw"]})])[0]
    r.rebuild(Logbook(qsos))
    return r


def test_lotws_state_wins_over_qrzs(cty):
    # QRZ says WM5S is in TX, with LoTW confirmed; LoTW's QSL says MS.
    qrz = qso_from_adif({"call": "WM5S", "band": "10m", "mode": "FT8", "qso_date": "20261111",
                         "time_on": "1530", "state": "TX", "lotw_qsl_rcvd": "Y"}, cty, None,
                        "qrz")
    lq = qso_from_lotw(fields(qsl("WM5S", state="MS", band="10M")), cty)
    for order in ((qrz, lq), (lq, qrz)):
        r = _was(*order, rule="5bwas")
        assert r.status(("MS", "10m")) == CONFIRMED and r.status(("TX", "10m")) == NEW


def test_a_qsl_with_no_state_doesnt_confirm_was(cty):
    # QRZ says LoTW confirmed WF2A in NJ, but LoTW's QSL gives no state: LoTW
    # gives no WAS credit.  The QSO still counts as worked.
    qrz = qso_from_adif({"call": "WF2A", "band": "15m", "mode": "FT8", "qso_date": "20260923",
                         "time_on": "1200", "state": "NJ", "lotw_qsl_rcvd": "Y"}, cty, None,
                        "qrz")
    lq = qso_from_lotw(fields(qsl("WF2A", band="15M", date="20260923", time="120000")), cty)
    assert _was(qrz).status("NJ") == CONFIRMED
    assert _was(qrz, lq).status("NJ") == WORKED
    dxcc = build_rules([WantedSpec("dxcc", "dxcc", {"confirm": ["lotw"]})])[0]
    dxcc.rebuild(Logbook([qrz, lq]))
    assert dxcc.status("K") == CONFIRMED                  # other awards aren't affected


def _dxcc(*qsos):
    r = build_rules([WantedSpec("dxcc", "dxcc", {"confirm": ["lotw"]})])[0]
    r.rebuild(Logbook(qsos))
    return r


def test_lotws_entity_wins_over_the_callsigns(cty):
    # TO3E was in Martinique; cty.dat (and QRZ) say France.  LoTW's QSL says
    # DXCC 84, which cty.csv makes Martinique.
    qrz = qso_from_adif({"call": "TO3E", "band": "40m", "mode": "FT8", "qso_date": "20260529",
                         "time_on": "0100", "lotw_qsl_rcvd": "Y", "cqz": "14"}, cty, None, "qrz")
    lq = qso_from_lotw(fields(qsl("TO3E", band="40M", date="20260529", time="010000",
                                  DXCC="84", COUNTRY="MARTINIQUE", CQZ="8", ITUZ="11")), cty)
    assert (lq.dxcc, lq.country, lq.cqz, lq.ituz) == ("FM", "MARTINIQUE", 8, 11)
    for order in ((qrz, lq), (lq, qrz)):
        assert _dxcc(*order).confirmed == {"FM"}
        merged = Logbook(order).qsos
        assert len(merged) == 1 and (merged[0].dxcc, merged[0].cqz) == ("FM", 8)


def test_a_wae_entitys_number_is_its_parents(cty):
    lq = qso_from_lotw(fields(qsl("IT9XYZ", DXCC="248")), cty)
    assert lq.dxcc == "I"


def test_without_cty_csv_the_callsign_decides(cty):
    bare = CtyDat()
    bare.load(CTY_PATH)
    lq = qso_from_lotw(fields(qsl("TO3E", DXCC="84", CQZ="8")), bare)
    assert lq.dxcc == "F" and lq.lotw_wins == ("cqz",)
    unknown = qso_from_lotw(fields(qsl("TO3E", DXCC="999")), cty)
    assert unknown.dxcc == "F" and unknown.lotw_wins == ()


def test_a_us_qsl_from_another_entity_has_no_state(cty):
    # KP2BH: cty.dat has the call as a US exact entry; LoTW credits the US
    # Virgin Islands (285), which isn't a WAS state.
    lq = qso_from_lotw(fields(qsl("KP2BH", DXCC="285", state="FL")), cty)
    assert (lq.dxcc, lq.state) == ("KP2", "")


def test_a_qsl_in_no_other_log_still_counts(cty):
    lq = qso_from_lotw(fields(qsl("W0OVX", state="ND", band="40M")), cty)
    assert _was(lq, rule="5bwas").status(("ND", "40m")) == CONFIRMED


def test_the_adif_input_reads_the_saved_copy_last(cty, tmp_path):
    log_file = tmp_path / "log.adi"
    log_file.write_text("<call:4>WM5S <band:3>10m <mode:3>FT8 <qso_date:8>20261111"
                        " <time_on:4>1530 <state:2>TX <eor>\n")
    store = LotwStore(tmp_path / "lotw")
    store.save([qsl("WM5S", state="MS", band="10M")], "2026-11-12 08:00:00")
    inp = AdifInput([log_file], cty, None, lotw=store)
    logbook, _ = inp.load()
    assert [(q.state, q.confirmations, q.sources) for q in logbook.qsos] == [
        ("MS", {"lotw"}, {"log.adi", "lotw"})]
    assert store.path in inp.paths and not inp.changed()
    store.merge([qsl("VK3XY")], "2026-12-01 09:00:00")
    os.utime(store.path, (1, 1))
    assert inp.changed()


# ══════════════════════════════════════════════════════════════════════════════
#  Config
# ══════════════════════════════════════════════════════════════════════════════

def write(path, text, mode=0o600):
    path.write_text(text)
    path.chmod(mode)
    return path


def test_lotw_config_and_show_config_hides_the_password(tmp_path):
    write(tmp_path / "config.toml", f"""
[inputs.lotw]
enabled  = true
username = "{USER}"
password = "{PASSWORD}"
dir      = "lotwdir"
""")
    cfg = load_config(config_dir=tmp_path)
    lw = cfg.inputs.lotw
    assert (lw.enabled, lw.username, lw.password, lw.dir, lw.refresh_minutes) == (
        True, USER, PASSWORD, tmp_path / "lotwdir", 60)
    assert lw.password_file == tmp_path / "config.toml"
    shown = show_config(cfg)
    assert PASSWORD not in shown and 'password = "****"' in shown
    assert password_file_warning(lw) is None
    (tmp_path / "config.toml").chmod(0o644)
    assert "holds your LoTW password" in password_file_warning(lw)
    assert not make_config({}).inputs.lotw.enabled
    with pytest.raises(ConfigError, match="inputs.lotw.refresh_minutes must be 1 or more"):
        make_config({"inputs": {"lotw": {"refresh_minutes": 0}}})


def test_login_from_the_environment(monkeypatch):
    lw = make_config({}).inputs.lotw
    assert lotw.resolve_login(lw) == (None, None)
    monkeypatch.setenv("LOTW_USERNAME", USER)
    monkeypatch.setenv("LOTW_PASSWORD", PASSWORD)
    assert lotw.resolve_login(lw) == (USER, PASSWORD)


def test_a_new_profile_leaves_the_password_out():
    text = f'[inputs.lotw]\nusername = "{USER}"\npassword = "{PASSWORD}"\n'
    out = profile_from_config(text, "parks", "config.toml", "2026-12-14")
    assert PASSWORD not in out and "# password: set in config.toml, not copied here" in out


# ══════════════════════════════════════════════════════════════════════════════
#  Engine
# ══════════════════════════════════════════════════════════════════════════════

@pytest.fixture
def engine(tmp_path, monkeypatch):
    import jtcon.core.adif
    monkeypatch.setattr(jtcon.core.adif, "WSJT_LOG_SEARCH_PATHS", [])

    def _make(**settings):
        layer = {"inputs": {"cty": str(CTY_PATH), "hamdat": str(tmp_path / "no.db"),
                            "lotw": {"enabled": True, "username": USER, "password": PASSWORD,
                                     "dir": str(tmp_path / "lotw"), **settings}},
                 "wanted": [{"rule": "5bwas", "confirm": ["lotw"]}]}
        e = Engine(make_config(layer), None, FakeSock())
        e.events = []
        e.subscribe(e.events.append)
        return e
    return _make


def logs(e):
    return [ev.text for ev in e.events if isinstance(ev, LogLine)]


async def refresh(e):
    e.sync()
    for _ in range(200):
        if not e._reloading:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("reload did not finish")


def test_engine_loads_the_copy_then_refreshes_into_the_logbook(fake, engine, tmp_path):
    LotwStore(tmp_path / "lotw").save([qsl("WM5S", state="MS", band="10M")],
                                      "2026-11-12 08:00:00")
    e = engine()
    assert e._load_inputs()
    assert any(t.startswith("[lotw] Using lotw-qsls.adif (1 QSLs, today); refreshed every"
                            " 60 min") for t in logs(e))
    assert any(t.endswith("and the saved LoTW QSL list — 1 calls") for t in logs(e))
    assert e.rules[0].confirmed == {("MS", "10m")}
    fake.add("2026-12-01 09:00:00", "W0OVX", state="ND", band="40M")
    asyncio.run(refresh(e))
    assert "[lotw] New QSLs: W0OVX 40m (ND)" in logs(e)
    assert logs(e)[-1] == "[wanted] ✅ Now confirmed: 5BWAS ND/40m"
    assert e.rules[0].confirmed == {("MS", "10m"), ("ND", "40m")}


def test_engine_first_start_downloads_in_the_background(engine):
    e = engine()
    assert e._load_inputs()
    assert ("[lotw] No saved download yet — the first download runs in the background;"
            " refreshed every 60 min") in logs(e)
    assert ("[adif] No QSOs yet: the LoTW QSL list loads after its first download"
            in logs(e))


def test_engine_without_a_login_turns_lotw_off(engine):
    e = engine(password="")
    assert e._load_inputs() and e.lotw is None
    assert ("[lotw] No username or password: set them in [inputs.lotw], or LOTW_USERNAME"
            " and LOTW_PASSWORD — LoTW is off") in logs(e)


def test_list_missing_reads_the_saved_copy(tmp_path, monkeypatch, capsys):
    import jtcon.cli
    import jtcon.core.adif
    monkeypatch.setattr(jtcon.core.adif, "WSJT_LOG_SEARCH_PATHS", [])
    LotwStore(tmp_path / "lotw").save([qsl("W0OVX", state="ND", band="40M")],
                                      "2026-12-01 09:00:00")
    config = write(tmp_path / "config.toml", f"""
[inputs]
cty    = "{CTY_PATH}"
hamdat = "{tmp_path / 'none.db'}"
[inputs.lotw]
enabled = true
dir     = "{tmp_path / 'lotw'}"
""")
    with pytest.raises(SystemExit) as exit:
        jtcon.cli.main(["--config", str(config), "--list-missing", "--json", "--wanted", "5bwas"])
    assert exit.value.code == 0
    import json
    out = json.loads(capsys.readouterr().out)
    assert out["sources"] == ["LoTW QSLs (saved copy: 1 QSLs, today)"]
    assert "ND/40m" not in {m["key"] for m in out["rules"][0]["missing"]}
