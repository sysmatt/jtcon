"""cty.dat parsing and callsign → entity lookup."""

import pytest

from jtcon.core.cty import WAE_DXCC_PARENTS, CtyDat, _strip_overrides
from jtcon.core.decode import _entity_info
from conftest import CTY_PATH


def _summary(cty, call):
    r = cty.lookup(call)
    return r and (r["primary_prefix"], r["country"], r["cqz"], r["ituz"], r["continent"])


@pytest.mark.parametrize("call, expected", [
    ("W1ABC",      ("K",    "United States", 5, 8, "NA")),
    ("w1abc",      ("K",    "United States", 5, 8, "NA")),
    ("VK3XY",      ("VK",   "Australia", 30, 59, "OC")),
    ("JA1XYZ",     ("JA",   "Japan", 25, 45, "AS")),
    ("KL7ABC",     ("KL",   "Alaska", 1, 1, "NA")),
    ("EA8ABC",     ("EA8",  "Canary Islands", 33, 36, "AF")),
    ("UA9ABC",     ("UA9",  "Asiatic Russia", 17, 30, "AS")),
    ("4U1UN",      ("4U1U", "United Nations HQ", 5, 8, "NA")),
    # Portable / operating-condition suffixes and call-area digits are ignored.
    ("W1ABC/P",    ("K",    "United States", 5, 8, "NA")),
    ("W1ABC/QRP",  ("K",    "United States", 5, 8, "NA")),
    ("K1ABC/MM",   ("K",    "United States", 5, 8, "NA")),
    ("W1ABC/7",    ("K",    "United States", 5, 8, "NA")),
    # Compound calls: the shorter part is the location prefix, on either side.
    ("KH6/W1XX",   ("KH6",  "Hawaii", 31, 61, "OC")),
    ("W1XX/KH6",   ("KH6",  "Hawaii", 31, 61, "OC")),
    ("VP2E/W1ABC", ("VP2E", "Anguilla", 8, 11, "NA")),
    ("W1ABC/VP2E", ("VP2E", "Anguilla", 8, 11, "NA")),
    ("F/G4ABC",    ("F",    "France", 14, 27, "EU")),
    # Unknown prefix, nothing left after stripping.
    ("Q0ZZZ",      None),
    ("/P",         None),
])
def test_lookup(cty, call, expected):
    assert _summary(cty, call) == expected


def test_prefix_overrides(cty):
    # Canada is CQ 5 / ITU 9, but VE2 carries an [4] ITU-zone override.
    assert _summary(cty, "VE3ABC") == ("VE", "Canada", 5, 9, "NA")
    assert _summary(cty, "VE2ABC") == ("VE", "Canada", 5, 4, "NA")
    # CH2(2): CQ-zone override.
    assert _summary(cty, "CH2ABC")[2] == 2


def test_exact_callsign_entries(cty):
    # =VE2FK[9] is an exact-match entry with its own ITU zone.
    assert _summary(cty, "VE2FK") == ("VE", "Canada", 5, 9, "NA")
    assert _summary(cty, "VE2FKX") == ("VE", "Canada", 5, 4, "NA")


def test_lookup_returns_a_copy(cty):
    cty.lookup("W1ABC")["country"] = "changed"
    assert cty.lookup("W1ABC")["country"] == "United States"


def test_loaded_counts(cty):
    assert len(cty._prefixes) == 4798
    assert len(cty._exact) == 2708


def test_strip_overrides():
    assert _strip_overrides("VE2[4]") == ("VE2", {"ituz": 4})
    assert _strip_overrides("CI0(2)[4]") == ("CI0", {"cqz": 2, "ituz": 4})
    assert _strip_overrides("XX9{AS}") == ("XX9", {"continent": "AS"})
    assert _strip_overrides("K") == ("K", {})


def test_entity_info_shape(cty):
    assert _entity_info(cty, "VK3XY") == {
        "primary_prefix": "VK", "dxcc": "VK", "entity": "Australia", "cq_zone": 30,
        "itu_zone": 59, "continent": "OC",
    }
    assert _entity_info(cty, None) == {}
    assert _entity_info(cty, "Q0ZZZ") == {}


@pytest.mark.parametrize("call, prefix, dxcc", [
    ("IG9ABC", "*IG9", "I"),          # African Italy
    ("IT9XYZ", "*IT9", "I"),          # Sicily
    ("TA1AB",  "*TA1", "TA"),         # European Turkey
    ("4U1VIC", "OE",   "OE"),         # an exact entry: Vienna counts as Austria
    ("4U1UN",  "4U1U", "4U1U"),       # the UN in New York is an entity of its own
    ("I1ABC",  "I",    "I"),
])
def test_a_wae_entity_counts_as_its_dxcc_parent(cty, call, prefix, dxcc):
    e = cty.lookup(call)
    assert (e["primary_prefix"], e["dxcc"]) == (prefix, dxcc)


def test_every_wae_entity_has_a_parent(cty):
    wae = {e["primary_prefix"].upper(): e["dxcc"] for e in cty.entities
           if e["primary_prefix"].startswith("*")}
    assert wae == WAE_DXCC_PARENTS
    assert len(cty.entities) - len(cty.dxcc_entities()) == len(wae) == 6


def test_an_unlisted_wae_entity_goes_to_the_prefix_that_starts_its_own():
    c = CtyDat()
    c._parse("Italy:  15:  28:  EU:   42.82:   -12.58:    -1.0:  I:\n    I;\n"
             "Somewhere:  15:  28:  EU:   42.82:   -12.58:    -1.0:  *IX9/z:\n    IX9;\n"
             "Nowhere:  15:  28:  EU:   42.82:   -12.58:    -1.0:  *Q9:\n    Q9;\n")
    assert c.lookup("IX9AB")["dxcc"] == "I"
    assert c.lookup("Q9AB")["dxcc"] == "*Q9"


@pytest.mark.parametrize("call, dxcc", [
    ("KG4AB",    "KG4"),          # two letters: Guantanamo Bay
    ("KG4NE",    "KG4"),          # cty.dat's own exact entry
    ("KG4ABC",   "K"),            # three letters: a US call
    ("KG4BLR/P", "K"),
    ("KG4A",     "K"),            # one letter: a US call
    ("W1ABC/KG4", "KG4"),         # operating from Guantanamo
])
def test_kg4_is_guantanamo_only_with_a_two_letter_suffix(cty, call, dxcc):
    assert cty.lookup(call)["dxcc"] == dxcc


def test_cty_csv_gives_each_entity_its_adif_number(cty):
    assert len(cty.by_adif) == 340              # 346 entries; 6 WAE share a number
    assert (cty.by_adif[84], cty.by_adif[227], cty.by_adif[291]) == ("FM", "F", "K")
    assert (cty.by_adif[248], cty.by_adif[206]) == ("I", "OE")     # not *IG9, *4U1V
    assert cty.entity("FM")["country"] == "Martinique" and cty.entity("XX") is None


def test_prepare_cty_loads_cty_csv_beside_cty_dat(tmp_path):
    import shutil
    from jtcon.core.cty import prepare_cty
    shutil.copy(CTY_PATH, tmp_path / "cty.dat")
    log, c = [], CtyDat()
    prepare_cty(c, tmp_path / "cty.dat", log.append)
    assert log[-2].startswith("[cty.csv] not found — downloading from"
                              " https://www.country-files.com/cty/cty.csv")
    assert log[-1] == ("[cty.csv] Download failed: tests never download cty.dat — LoTW"
                       " QSLs' DXCC entities come from the callsign")
    assert c.by_adif == {} and c.lookup("VK3XY")["dxcc"] == "VK"
    shutil.copy(CTY_PATH.with_suffix(".csv"), tmp_path / "cty.csv")
    log, c = [], CtyDat()
    prepare_cty(c, tmp_path / "cty.dat", log.append)
    assert log[-1] == "[cty.csv] Loaded 340 DXCC numbers" and c.by_adif[84] == "FM"
