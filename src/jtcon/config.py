"""Settings: built-in defaults, the TOML config file, profiles and CLI overrides.

Layers, later ones winning:

    built-in defaults
    ~/.config/jtcon/config.toml        (or --config FILE)
    profiles/<name>.toml               (--profile NAME, next to the config file)
    command-line flags

Tables merge key by key; any other value, lists included, replaces the one
below it.  So a profile with [[wanted]] entries replaces the whole rule list.
"""

import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from jtcon.core.cty import CTY_DAT_DEFAULT
from jtcon.core.hamdat import HAMDAT_DB_DEFAULT
from jtcon.core.messages import _CALLSIGN_RE
from jtcon.core.patterns import _PLAIN_CALL_RE, inline_patterns
import jtcon.core.lotw as _lotw
import jtcon.core.qrz as _qrz


CONFIG_FILE  = "config.toml"
PROFILES_DIR = "profiles"


class ConfigError(Exception):
    """A config file or override that can't be used; the message says why and where."""


def write_private(path: Path, text: str) -> None:
    """Create *path* readable by its owner only: it may come to hold an API key."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def replace_private(path: Path, text: str) -> None:
    """Write *path* anew, private, in one step: a new file beside it, then
    renamed over it, so a crash can't leave half a file."""
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    write_private(new, text)
    os.replace(new, path)


def default_config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else Path.home() / ".config") / "jtcon"


# ══════════════════════════════════════════════════════════════════════════════
#  Wanted rules registry
# ══════════════════════════════════════════════════════════════════════════════

CONFIRM_SOURCES = ("lotw", "qrz", "eqsl", "card")

_REQUIRED = object()   # marks a rule setting with no default


@dataclass(frozen=True)
class RuleInfo:
    key:      str
    kind:     str    # "award" (✅❓❌ status) or "watch" (hit or no hit)
    label:    str
    settings: dict = field(default_factory=dict)   # name -> default, or _REQUIRED


RULES = {r.key: r for r in (
    RuleInfo("dxcc",      "award", "DXCC entity",                  {"confirm": ["lotw"]}),
    RuleInfo("cqz",       "award", "CQ zone (WAZ)",                {"confirm": ["lotw"]}),
    RuleInfo("ituz",      "award", "ITU zone",                     {"confirm": ["lotw"]}),
    RuleInfo("country",   "award", "Country name",                 {"confirm": ["lotw"]}),
    RuleInfo("was",       "award", "Worked All States; needs hamdat",
             {"confirm": ["lotw"]}),
    RuleInfo("5bwas",     "award", "5-Band WAS on the current band; needs hamdat",
             {"confirm": ["lotw"]}),
    RuleInfo("grid",      "award", "4-character grid square (busy on FT8)",
             {"confirm": ["lotw"]}),
    RuleInfo("pota",      "watch", "POTA activators (POTA in the message)"),
    RuleInfo("sota",      "watch", "SOTA activators (SOTA in the message)"),
    RuleInfo("iota",      "watch", "IOTA stations (IOTA in the message)"),
    RuleInfo("callsigns", "watch", "Callsign watchlist",
             {"calls": [], "files": []}),
    RuleInfo("message",   "watch", "Message watchlist",
             {"patterns": [], "files": []}),
    RuleInfo("states",    "watch", "US states; needs hamdat",
             {"states": [], "file": ""}),
)}

DEFAULT_WANTED = ("dxcc", "cqz", "country")


@dataclass
class WantedSpec:
    """One [[wanted]] entry: which rule, its instance name, and its settings."""
    rule:     str
    name:     str
    settings: dict


# ══════════════════════════════════════════════════════════════════════════════
#  Effective configuration
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class UdpConfig:
    host:  str = "0.0.0.0"
    port:  int = 2237
    proxy: list = field(default_factory=list)   # localhost ports to forward to


@dataclass
class DisplayConfig:
    show:      str  = "cq"     # "cq": CQs and wanted hits; "all": every decode
    show_time: bool = False
    color:     bool = True
    mouse:     bool = False
    debug:     bool = False
    ui:        str  = "classic"   # front end: "classic", "textual" or "gui"
    wanted_timeout_minutes: int = 10   # textual: unheard this long, off the Wanted table
    layout:    str  = "auto"      # textual: "wanted", "decodes", "side", "stacked"
    theme:     str  = "dark"      # gui: "dark", "light", or "system" (the desktop's own)


@dataclass
class ScopeConfig:
    decodes: str = "cq"        # check "cq" decodes only, or "all"


@dataclass
class QrzConfig:
    enabled:         bool        = False
    api_key:         str | None  = None   # else QRZ_API_KEY, else qrzlog's qrzlog.ini
    api_key_file:    Path | None = None   # the config file that set api_key
    dir:             Path        = field(default_factory=lambda: _qrz.QRZ_DATA_DIR)
    keep:            int         = 5      # full-download sets kept
    refresh_minutes: int         = 15


@dataclass
class LotwConfig:
    enabled:         bool        = False
    username:        str | None  = None   # else LOTW_USERNAME
    password:        str | None  = None   # else LOTW_PASSWORD
    password_file:   Path | None = None   # the config file that set password
    dir:             Path        = field(default_factory=lambda: _lotw.LOTW_DATA_DIR)
    refresh_minutes: int         = 60


@dataclass
class InputsConfig:
    cty:    Path = CTY_DAT_DEFAULT
    adif:   list = field(default_factory=list)  # besides the auto-discovered WSJT-X log
    hamdat: Path = HAMDAT_DB_DEFAULT
    qrz:    QrzConfig = field(default_factory=QrzConfig)
    lotw:   LotwConfig = field(default_factory=LotwConfig)


@dataclass
class FiltersConfig:
    # A station worked within this many days isn't wanted for what that QSO
    # covers (see core/wanted), nor for watchlists; 0 = today only; -1 = never
    suppress_worked_within_days: int = 5
    # Calls never shown or alerted on; a base call covers its portable forms.
    ignore: list = field(default_factory=list)


@dataclass
class ActionsConfig:
    # Colour wanted stations in WSJT-X's Band Activity window (Highlight Callsign).
    highlight:            bool        = True
    highlight_background: str         = "#ffa500"
    highlight_foreground: str         = "#000000"
    ntfy_topic:           str | None  = None
    script_on_wanted:     Path | None = None
    script_on_log_reload: Path | None = None
    json_log:             Path | None = None
    qrz_upload:           bool        = False   # send each logged QSO to QRZ


@dataclass
class Config:
    udp:     UdpConfig     = field(default_factory=UdpConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    scope:   ScopeConfig   = field(default_factory=ScopeConfig)
    inputs:  InputsConfig  = field(default_factory=InputsConfig)
    wanted:  list          = field(default_factory=list)   # [WantedSpec]
    filters: FiltersConfig = field(default_factory=FiltersConfig)
    actions: ActionsConfig = field(default_factory=ActionsConfig)
    sources: list          = field(default_factory=list)   # files loaded, in order
    # Session only, never saved: [[wanted]] names switched off while running.
    rules_off: set         = field(default_factory=set)

    @property
    def active_wanted(self) -> list:
        """The [[wanted]] entries in use: all but those switched off."""
        return [w for w in self.wanted if w.name not in self.rules_off]

    def rule(self, key: str) -> WantedSpec | None:
        return next((w for w in self.wanted if w.rule == key), None)

    @property
    def evaluate_all(self) -> bool:
        return self.scope.decodes == "all"

    @property
    def show_all(self) -> bool:
        return self.display.show == "all"

    def as_dict(self) -> dict:
        """The effective settings in config-file shape (what --show-config prints)."""
        a = self.actions
        actions: dict = {"highlight": {"enabled": a.highlight,
                                       "background": a.highlight_background,
                                       "foreground": a.highlight_foreground}}
        if a.ntfy_topic:
            actions["ntfy"] = {"topic": a.ntfy_topic}
        script = {k: str(v) for k, v in (("on_wanted", a.script_on_wanted),
                                         ("on_log_reload", a.script_on_log_reload)) if v}
        if script:
            actions["script"] = script
        if a.json_log:
            actions["json_log"] = {"file": str(a.json_log)}
        actions["qrz"] = {"upload": a.qrz_upload}
        q = self.inputs.qrz
        qrz = {"enabled": q.enabled, "dir": str(q.dir), "keep": q.keep,
               "refresh_minutes": q.refresh_minutes}
        if q.api_key:
            qrz["api_key"] = "****" + q.api_key[-4:]     # never print the key itself
        lw = self.inputs.lotw
        lotw = {"enabled": lw.enabled, "dir": str(lw.dir),
                "refresh_minutes": lw.refresh_minutes}
        if lw.username:
            lotw["username"] = lw.username
        if lw.password:
            lotw["password"] = "****"                    # nor any of the password
        return {
            "udp":     {"host": self.udp.host, "port": self.udp.port, "proxy": list(self.udp.proxy)},
            "display": vars(self.display).copy(),
            "scope":   vars(self.scope).copy(),
            "inputs":  {"cty": str(self.inputs.cty), "adif": [str(p) for p in self.inputs.adif],
                        "hamdat": str(self.inputs.hamdat), "qrz": qrz, "lotw": lotw},
            "filters": vars(self.filters).copy(),
            "actions": actions,
            "wanted":  [{"rule": w.rule, "name": w.name, **_settings_out(w.settings)}
                        for w in self.wanted],
        }


def _settings_out(settings: dict) -> dict:
    return {k: (str(v) if isinstance(v, Path) else
                [str(x) for x in v] if isinstance(v, list) else v)
            for k, v in settings.items()}


# ══════════════════════════════════════════════════════════════════════════════
#  Validation of one layer (a file or the CLI), before merging
# ══════════════════════════════════════════════════════════════════════════════

_PATH  = "path"
_COLOR = "color"
_CALL  = "call"


def _choice(*values):
    return ("choice", values)


_SCHEMA = {
    "udp":     {"host": str, "port": int, "proxy": [int]},
    "display": {"show": _choice("cq", "all"), "show_time": bool, "color": bool,
                "mouse": bool, "debug": bool, "ui": _choice("classic", "textual", "gui"),
                "wanted_timeout_minutes": int,
                "layout": _choice("auto", "wanted", "decodes", "side", "stacked"),
                "theme": _choice("dark", "light", "system")},
    "scope":   {"decodes": _choice("cq", "all")},
    "inputs":  {"cty": _PATH, "adif": [_PATH], "hamdat": _PATH,
                "qrz": {"enabled": bool, "api_key": str, "dir": _PATH, "keep": int,
                        "refresh_minutes": int},
                "lotw": {"enabled": bool, "username": str, "password": str, "dir": _PATH,
                         "refresh_minutes": int}},
    "filters": {"suppress_worked_within_days": int, "ignore": [_CALL]},
    "actions": {
        "highlight": {"enabled": bool, "background": _COLOR, "foreground": _COLOR},
        "ntfy":     {"topic": str},
        "script":   {"on_wanted": _PATH, "on_log_reload": _PATH},
        "json_log": {"file": _PATH},
        "qrz":      {"upload": bool},
    },
}

_RULE_SETTINGS = {
    "confirm": [_choice(*CONFIRM_SOURCES)],
    "files":   [_PATH],
    "calls":   [str],
    "patterns": [str],
    "states":  [str],
    "file":    _PATH,
}


def _type_name(kind) -> str:
    if isinstance(kind, list):
        return f"a list of {_type_name(kind[0])}s"
    if isinstance(kind, tuple):
        return " or ".join(json.dumps(v) for v in kind[1])
    return {str: "a string", int: "an integer", bool: "true or false",
            _PATH: "a path", _COLOR: 'a colour like "#ffa500"', _CALL: "a callsign"}[kind]


def _check_value(value, kind, where: str, base_dir: Path):
    """Validate *value* against *kind*; returns it normalized (paths made absolute)."""
    if isinstance(kind, list):
        items = value if isinstance(value, list) else [value]   # a single value is fine
        return [_check_value(v, kind[0], where, base_dir) for v in items]
    if isinstance(kind, tuple):
        if value not in kind[1]:
            raise ConfigError(f"{where} must be {_type_name(kind)}, not {value!r}")
        return value
    if kind is _COLOR:
        if not (isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
            raise ConfigError(f"{where} must be {_type_name(kind)}, not {value!r}")
        return value.lower()
    if kind is _CALL:
        if not (isinstance(value, str) and _CALLSIGN_RE.match(value.strip())):
            raise ConfigError(f"{where} must be {_type_name(kind)}, not {value!r}")
        return value.strip().upper()
    if kind is _PATH:
        if not isinstance(value, str) or not value:
            raise ConfigError(f"{where} must be a path")
        p = Path(value).expanduser()
        return str(p if p.is_absolute() else base_dir / p)
    # bool is an int subclass in Python; don't let true pass as a port.
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ConfigError(f"{where} must be {_type_name(kind)}, not {value!r}")
    return value


def _check_table(raw: dict, schema: dict, where: str, base_dir: Path) -> dict:
    out = {}
    for key, value in raw.items():
        here = f"{where}.{key}" if where else key
        if key not in schema:
            known = ", ".join(schema)
            raise ConfigError(f"unknown setting {here!r} (known here: {known})")
        kind = schema[key]
        if isinstance(kind, dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{here} must be a table ([{here}])")
            out[key] = _check_table(value, kind, here, base_dir)
        else:
            out[key] = _check_value(value, kind, here, base_dir)
    return out


def _check_wanted(entries, base_dir: Path) -> list:
    if not isinstance(entries, list):
        raise ConfigError("wanted must be a list of [[wanted]] tables")
    out = []
    for i, entry in enumerate(entries, 1):
        where = f"[[wanted]] #{i}"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be a table")
        rule = entry.get("rule")
        if rule not in RULES:
            raise ConfigError(f"{where}: rule must be one of {', '.join(RULES)}; got {rule!r}")
        where = f"{where} (rule {rule!r})"
        checked = {"rule": rule}
        for key, value in entry.items():
            if key == "rule":
                continue
            if key == "name":
                checked["name"] = _check_value(value, str, f"{where} name", base_dir)
            elif key in RULES[rule].settings:
                checked[key] = _check_value(value, _RULE_SETTINGS[key], f"{where} {key}",
                                            base_dir)
            else:
                known = ", ".join(["name", *RULES[rule].settings])
                raise ConfigError(f"{where}: unknown setting {key!r} (known: {known})")
        out.append(checked)
    return out


def check_layer(raw: dict, base_dir: Path) -> dict:
    """Validate one layer and make its relative paths absolute against *base_dir*."""
    wanted = raw.get("wanted")
    out = _check_table({k: v for k, v in raw.items() if k != "wanted"}, _SCHEMA, "", base_dir)
    if wanted is not None:
        out["wanted"] = _check_wanted(wanted, base_dir)
    return out


# ══════════════════════════════════════════════════════════════════════════════
#  Loading and merging
# ══════════════════════════════════════════════════════════════════════════════

def _read_toml(path: Path) -> dict:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"{path}: file not found") from None
    except OSError as exc:
        raise ConfigError(f"{path}: {exc.strerror}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from None


def _load_layer(path: Path) -> dict:
    try:
        return check_layer(_read_toml(path), path.parent)
    except ConfigError as exc:
        if str(exc).startswith(str(path)):
            raise
        raise ConfigError(f"{path}: {exc}") from None


def merge(base: dict, over: dict) -> dict:
    """Tables merge key by key; every other value (lists too) replaces."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def profile_path(profile: str, config_file: Path) -> Path:
    """A profile name lives in profiles/ next to the config file; a path is used as is."""
    if "/" in profile or profile.endswith(".toml"):
        return Path(profile).expanduser()
    return config_file.parent / PROFILES_DIR / f"{profile}.toml"


PROFILE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def profile_names(config_file: Path) -> list:
    """The profiles in profiles/ next to the config file, by name."""
    folder = config_file.parent / PROFILES_DIR
    try:
        return sorted((p.stem for p in folder.glob("*.toml") if p.is_file()), key=str.lower)
    except OSError:
        return []


def new_profile_text(name: str, source: str, day: str) -> str:
    """A new, empty profile: what it is, and nothing set yet."""
    return (
        f'# Profile "{name}", made on {day}.\n'
        f"# Use it with:  jtcon --profile {name}   (or the window's Profile menu)\n"
        "#\n"
        f"# A profile is layered on top of {source}: only what's set here is\n"
        f"# different; everything else is {source}'s.  Any [[wanted]] entries here\n"
        f"# replace {source}'s whole list.  Relative paths here are relative to this\n"
        "# file's folder.\n"
        "# Check it with:  jtcon --show-config --profile " + name + "\n"
    )


_SECRET_LINE_RE = re.compile(r"^([ \t]*)(api_key|password)[ \t]*=.*$", re.MULTILINE)


def profile_from_config(text: str, name: str, source: str, day: str) -> str:
    """A new profile's text: *text* (the main config file) under a header
    explaining profiles, with any api_key or password line commented out."""
    header = (
        f'# Profile "{name}": copied from {source} on {day}.\n'
        f"# Use it with:  jtcon --profile {name}\n"
        "#\n"
        f"# A profile is layered on top of {source}.  Keep only what you want to be\n"
        "# different, and delete the rest: anything left here overrides\n"
        f"# {source}, even after you change {source} later.  Any [[wanted]]\n"
        f"# entries here replace {source}'s whole list; delete them all to keep\n"
        f"# {source}'s rules.  Relative paths here are relative to this file's folder.\n"
        "# Check it with:  jtcon --show-config --profile " + name + "\n"
        "\n"
    )
    body = _SECRET_LINE_RE.sub(
        lambda m: f"{m.group(1)}# {m.group(2)}: set in {source}, not copied here", text)
    return header + body


def load_config(config_file: str | Path | None = None, profile: str | None = None,
                overrides: dict | None = None, wanted: str | None = None,
                config_dir: Path | None = None, ignore: list | None = None) -> Config:
    """
    Build the effective Config.  *config_file* None means the default file, which
    may be absent.  *overrides* is a layer in config-file shape (from the CLI,
    paths relative to the current directory).  *wanted* is a --wanted list.
    *ignore* (--ignore) adds to the configured filters.ignore list.
    """
    raw: dict = {}
    sources: list = []
    if config_file is None:
        path = (config_dir or default_config_dir()) / CONFIG_FILE
        if path.exists():
            raw, sources = _load_layer(path), [path]
    else:
        path = Path(config_file).expanduser()
        raw, sources = _load_layer(path), [path]
    key_file = path if _api_key(raw) else None
    password_file = path if _lotw_password(raw) else None
    if profile:
        ppath = profile_path(profile, path)
        if not ppath.exists():
            raise ConfigError(f"profile {profile!r} not found: {ppath}")
        layer = _load_layer(ppath)
        if _api_key(layer):
            key_file = ppath
        if _lotw_password(layer):
            password_file = ppath
        raw = merge(raw, layer)
        sources.append(ppath)
    if overrides:
        raw = merge(raw, check_layer(overrides, Path.cwd()))
    if ignore:
        extra = _check_value(ignore, [_CALL], "--ignore", Path.cwd())
        filters = raw.setdefault("filters", {})
        filters["ignore"] = [*filters.get("ignore", []), *extra]
    cfg = build_config(raw, wanted)
    cfg.sources = sources
    cfg.inputs.qrz.api_key_file = key_file
    cfg.inputs.lotw.password_file = password_file
    return cfg


@dataclass
class Startup:
    """How jtcon was started, to read the config again the same way (the
    window's File › Reload config): the config file, the profile, and the
    command line's settings, which win over the files.  *flags* names the
    option behind each setting it sets, for the settings editor:
    {("udp", "port"): "--port 2238"}."""
    config_file: Path | None = None
    profile:     str | None  = None
    overrides:   dict        = field(default_factory=dict)
    wanted:      str | None  = None
    ignore:      list        = field(default_factory=list)
    flags:       dict        = field(default_factory=dict)

    def load(self) -> Config:
        return load_config(self.config_file, self.profile, self.overrides or None,
                           self.wanted, ignore=self.ignore or None)

    @property
    def file(self) -> Path:
        """The main config file (which may not exist yet)."""
        if self.config_file:
            return Path(self.config_file).expanduser()
        return default_config_dir() / CONFIG_FILE

    @property
    def profile_file(self) -> Path | None:
        return profile_path(self.profile, self.file) if self.profile else None


def _api_key(layer: dict):
    return layer.get("inputs", {}).get("qrz", {}).get("api_key")


def _lotw_password(layer: dict):
    return layer.get("inputs", {}).get("lotw", {}).get("password")


# ══════════════════════════════════════════════════════════════════════════════
#  Building the Config from a merged, validated layer
# ══════════════════════════════════════════════════════════════════════════════

# The setting a --wanted RULE:VALUE token sets, per rule.
_CLI_SETTING = {"callsigns": "files", "message": "files", "states": "states",
                **{k: "confirm" for k, r in RULES.items() if r.kind == "award"}}


def _cli_value(rule: str, value: str, tok: str) -> dict:
    """Settings from the VALUE in --wanted RULE:VALUE; several values join with +."""
    setting = _CLI_SETTING.get(rule)
    if setting is None:
        raise ConfigError(f"--wanted {tok!r}: rule {rule!r} takes no value")
    parts = [v.strip() for v in value.split("+") if v.strip()]
    if not parts:
        raise ConfigError(f"--wanted {tok!r}: nothing after the ':'")
    where = f"--wanted {tok!r}"
    if rule == "callsigns":
        calls = [v for v in parts if _a_callsign(v)]
        files = [v for v in parts if v not in calls]
        return {key: _check_value(vals, _RULE_SETTINGS[key], where, Path.cwd())
                for key, vals in (("calls", calls), ("files", files)) if vals}
    if setting == "confirm":
        if parts == ["worked"]:
            return {"confirm": []}
        bad = [v for v in parts if v not in CONFIRM_SOURCES]
        if bad:
            raise ConfigError(f"{where}: confirm must be 'worked', or sources joined with +"
                              f" ({'+'.join(CONFIRM_SOURCES)}); not {bad[0]!r}")
    elif setting == "states" and any("/" in v or "." in v for v in parts):
        if len(parts) > 1:
            raise ConfigError(f"{where}: give either state codes or one file")
        return {"file": _check_value(parts[0], _PATH, where, Path.cwd())}
    return {setting: _check_value(parts, _RULE_SETTINGS[setting], where, Path.cwd())}


def _a_callsign(value: str) -> bool:
    """A --wanted callsigns: value that's a station, not a file: letters, digits
    and / only, with a letter and a digit (every callsign has both), and no file
    of that name here."""
    return bool(_PLAIN_CALL_RE.fullmatch(value) and re.search(r"[A-Za-z]", value)
                and re.search(r"\d", value) and not Path(value).expanduser().exists())


def _select_wanted(entries: list, selection: str) -> list:
    """
    Apply --wanted: comma-separated rule keys or [[wanted]] names; "none" for no
    rules.  RULE:VALUE sets the rule's main setting, e.g. callsigns:a.txt+b.txt
    (or calls: callsigns:K1ABC+W1AW), states:AK+DE, dxcc:worked.
    """
    tokens = [t.strip() for t in selection.split(",") if t.strip()]
    if tokens == ["none"]:
        return []
    out = []
    for tok in tokens:
        key, _, value = tok.partition(":")
        low = key.strip().lower()
        match = (next((e for e in entries if e.get("name", "").lower() == low), None)
                 or next((e for e in entries if e["rule"] == low), None))
        if match is None:
            if low not in RULES:
                raise ConfigError(f"--wanted: {key!r} is not a rule ({', '.join(RULES)})"
                                  " or the name of a [[wanted]] entry")
            match = {"rule": low}
        if value or tok.endswith(":"):
            match = {k: v for k, v in match.items()
                     if k not in ("file", "states", "files", "calls", "patterns")}
            match.update(_cli_value(match["rule"], value, tok))
        out.append(match)
    return out


def _wanted_spec(entry: dict) -> WantedSpec:
    info = RULES[entry["rule"]]
    name = entry.get("name") or info.key
    settings = {}
    for key, default in info.settings.items():
        if key in entry:
            settings[key] = entry[key]
        elif default is _REQUIRED:
            raise ConfigError(f"wanted rule {name!r} needs a {key!r} setting")
        else:
            settings[key] = list(default) if isinstance(default, list) else default
    for key in ("files", "file"):
        if key in settings:
            v = settings[key]
            settings[key] = [Path(p) for p in v] if isinstance(v, list) else (Path(v) if v else None)
    if "states" in settings:
        settings["states"] = [s.upper() for s in settings["states"]]
    if entry["rule"] == "states" and not (settings["states"] or settings["file"]):
        raise ConfigError(f"wanted rule {name!r} needs 'states' or 'file'")
    listed = {"callsigns": "calls", "message": "patterns"}.get(entry["rule"])
    if listed:                  # empty is fine: a list kept in the window, say
        try:
            inline_patterns(settings[listed], calls=listed == "calls")
        except re.error as exc:
            raise ConfigError(f"wanted rule {name!r}: {listed}: {exc.pattern!r} isn't a"
                              f" pattern jtcon can use: {exc}") from None
    return WantedSpec(info.key, name, settings)


def _check_names(specs: list) -> None:
    """Every rule instance needs its own name: it labels the hits and the columns."""
    seen: dict = {}
    for w in specs:
        other = seen.get(w.name.lower())
        if other is not None:
            if other.rule == w.rule and w.name == w.rule:
                raise ConfigError(f"rule {w.rule!r} is used twice; give each [[wanted]]"
                                  f" entry its own name, e.g. name = \"{w.rule.upper()}-QRZ\"")
            raise ConfigError(f"two [[wanted]] entries are named {w.name!r}")
        seen[w.name.lower()] = w


def build_config(raw: dict, wanted: str | None = None) -> Config:
    entries = raw.get("wanted", [{"rule": r} for r in DEFAULT_WANTED])
    if wanted is not None:
        entries = _select_wanted(entries, wanted)
    specs = [_wanted_spec(e) for e in entries]
    _check_names(specs)

    udp, disp = raw.get("udp", {}), raw.get("display", {})
    inp, act  = raw.get("inputs", {}), raw.get("actions", {})
    script    = act.get("script", {})
    hl        = act.get("highlight", {})

    def path(v):
        return Path(v) if v else None

    if disp.get("wanted_timeout_minutes", 1) < 1:
        raise ConfigError("display.wanted_timeout_minutes must be 1 or more,"
                          f" not {disp['wanted_timeout_minutes']}")
    qrz = dict(inp.get("qrz", {}))
    for key in ("keep", "refresh_minutes"):
        if key in qrz and qrz[key] < 1:
            raise ConfigError(f"inputs.qrz.{key} must be 1 or more, not {qrz[key]}")
    if "dir" in qrz:
        qrz["dir"] = Path(qrz["dir"])
    if not (qrz.get("api_key") or "").strip():
        qrz.pop("api_key", None)
    lotw = dict(inp.get("lotw", {}))
    if "refresh_minutes" in lotw and lotw["refresh_minutes"] < 1:
        raise ConfigError(f"inputs.lotw.refresh_minutes must be 1 or more,"
                          f" not {lotw['refresh_minutes']}")
    if "dir" in lotw:
        lotw["dir"] = Path(lotw["dir"])
    for key in ("username", "password"):
        if not (lotw.get(key) or "").strip():
            lotw.pop(key, None)

    for port in udp.get("proxy", []):
        if not 0 < port < 65536:
            raise ConfigError(f"udp.proxy: {port} is not a port number")
    if not 0 < udp.get("port", 2237) < 65536:
        raise ConfigError(f"udp.port: {udp['port']} is not a port number")

    return Config(
        udp=UdpConfig(**udp),
        display=DisplayConfig(**disp),
        scope=ScopeConfig(**raw.get("scope", {})),
        inputs=InputsConfig(cty=path(inp.get("cty")) or CTY_DAT_DEFAULT,
                            adif=[Path(p) for p in inp.get("adif", [])],
                            hamdat=path(inp.get("hamdat")) or HAMDAT_DB_DEFAULT,
                            qrz=QrzConfig(**qrz), lotw=LotwConfig(**lotw)),
        wanted=specs,
        filters=FiltersConfig(**raw.get("filters", {})),
        actions=ActionsConfig(highlight=hl.get("enabled", True),
                              highlight_background=hl.get("background", "#ffa500"),
                              highlight_foreground=hl.get("foreground", "#000000"),
                              ntfy_topic=act.get("ntfy", {}).get("topic"),
                              script_on_wanted=path(script.get("on_wanted")),
                              script_on_log_reload=path(script.get("on_log_reload")),
                              json_log=path(act.get("json_log", {}).get("file")),
                              qrz_upload=act.get("qrz", {}).get("upload", False)),
    )


# ══════════════════════════════════════════════════════════════════════════════
#  Output: --show-config, --list-rules, --init-config
# ══════════════════════════════════════════════════════════════════════════════

def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)   # a JSON string is a valid TOML string
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise TypeError(f"can't write {type(v).__name__} as TOML")


def to_toml(d: dict, prefix: str = "") -> str:
    """Write a dict of tables, arrays of tables and plain values as TOML."""
    lines, tables, arrays = [], [], []
    for key, value in d.items():
        if isinstance(value, dict):
            if value:                     # an empty table is the same as none
                tables.append((key, value))
        elif isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
            arrays.append((key, value))
        elif value is not None:
            lines.append(f"{key} = {_toml_value(value)}")
    out = "\n".join(lines)
    for key, value in tables:
        name = f"{prefix}{key}"
        body = to_toml(value, f"{name}.")
        has_plain = any(not isinstance(v, dict) for v in value.values())
        section = f"[{name}]\n{body}" if has_plain else body
        out += ("\n\n" if out else "") + section.strip("\n")
    for key, items in arrays:
        for item in items:
            out += ("\n\n" if out else "") + f"[[{prefix}{key}]]\n" + to_toml(item)
    return out


def show_config(cfg: Config) -> str:
    head = ["# Effective jtcon configuration"]
    if cfg.sources:
        head += [f"# from: {p}" for p in cfg.sources]
    else:
        head.append("# from: built-in defaults (no config file)")
    return "\n".join(head) + "\n\n" + to_toml(cfg.as_dict()) + "\n"


def list_rules() -> str:
    lines = ["Wanted rules (use in [[wanted]] rule = \"...\" or --wanted a,b,c):", ""]
    for r in RULES.values():
        lines.append(f"  {r.key:<10} {r.kind:<6} {r.label}")
        for key, default in r.settings.items():
            shown = ("(required)" if default is _REQUIRED else "(optional)" if default == ""
                     else f"default {_toml_value(default)}")
            lines.append(f"  {'':<10} {'':<6}   {key}: {shown}")
    lines += ["", f"Default rules: {', '.join(DEFAULT_WANTED)}",
              f"confirm sources: {', '.join(CONFIRM_SOURCES)}"
              "  (an empty list means worked is enough)",
              "", _RULE_EXAMPLES]
    return "\n".join(lines)


_RULE_EXAMPLES = r"""Values on the command line: RULE:VALUE, several values joined with +

  jtcon --wanted dxcc,callsigns:~/ham/wanted.txt+~/ham/club.txt
  jtcon --wanted callsigns:K1ABC+W1AW       (callsigns, or files, or both)
  jtcon --wanted message:~/ham/msgs.txt,pota
  jtcon --wanted 5bwas,states:AK+DE         (or states:~/ham/states.txt)
  jtcon --wanted dxcc:worked,cqz:worked     (confirm: worked = any QSO counts)
  jtcon --wanted dxcc:lotw+qrz,was          (LoTW or QRZ confirmations count)

Examples (config.toml):

  [[wanted]]
  rule  = "callsigns"
  calls = ["K1ABC", "^VK0"]       # K1ABC: that station (and K1ABC/P); ^VK0: a pattern
  files = ["~/ham/wanted.txt", "~/ham/club.txt"]   # and/or files; one: files = "x.txt"

  [[wanted]]
  rule     = "message"
  patterns = ['\bQRP\b']          # searched in the whole message

  [[wanted]]
  rule   = "states"
  states = ["AK", "DE"]           # or a file:  file = "~/ham/states.txt"

  [[wanted]]                      # the same rule twice: give each its own name
  rule = "was"                    # shown as WAS, counted by LoTW
  [[wanted]]
  rule    = "was"
  name    = "WAS-QRZ"             # shown as WAS-QRZ, counted by QRZ
  confirm = ["qrz"]

  [[wanted]]
  rule    = "dxcc"
  confirm = []                    # worked is enough; default ["lotw"]

Watchlist files: one entry per line; lines starting with # and blank lines
are skipped.

  callsigns  regex, searched in the callsign, upper/lower case alike
               ^VK          any VK station
               ^K1ABC$      exactly K1ABC
               /P$          portable stations
  message    regex, searched in the whole decoded message
               \bPOTA\b     POTA as a word anywhere in the message
  states     two-letter state codes, e.g.  AK"""


CONFIG_TEMPLATE = """\
# jtcon configuration.  Every setting is optional; the values shown commented
# out are the defaults.  Check the result with:  jtcon --show-config
#
# Profiles: files in profiles/<name>.toml next to this one, picked with
# --profile NAME, are layered on top of this file.  Tables merge setting by
# setting; [[wanted]] entries in a profile replace this file's whole list.
# Relative paths are relative to the file they're written in.

[udp]
# host  = "0.0.0.0"
# port  = 2237           # WSJT-X Settings → Reporting → UDP Server port
# proxy = [2238]         # forward every packet to these localhost ports (GridTracker etc.)

[display]
# show      = "cq"       # "cq": CQs plus wanted hits; "all": every decode
# show_time = false      # prefix each line with the local time
# color     = true
# mouse     = false      # mouse wheel scrolls; hold Shift to select text
# debug     = false      # dump raw packets
# ui        = "classic"  # or "textual": the new screen with a wanted-stations table;
#                        # or "gui": a desktop window (needs the jtcon[gui] install)
# wanted_timeout_minutes = 10   # textual: a station unheard this long leaves the table
# layout    = "auto"     # textual: "wanted", "decodes", "side" (by side), "stacked";
#                        # auto picks by the terminal's size
# theme     = "dark"     # the desktop window (ui = "gui"): "dark", "light", or
#                        # "system" for your desktop's own look

[scope]
# decodes = "cq"         # check CQ decodes only, or "all" (WSJT-X "CQ only" must be off)

[inputs]
# The WSJT-X log is found automatically; list any other ADIF files here.
# adif   = ["~/ham/old.adi"]
# hamdat = "~/.hamdat/hamdat.db"   # FCC database for US states
# cty    = "~/.jtcon_cty.dat"      # refreshed automatically when older than 30 days

# [inputs.qrz]                    # your QRZ logbook: confirmations, and a daily backup
# enabled = true
# api_key = "XXXX-XXXX-XXXX-XXXX" # from https://www.qrz.com/docs/logbook30/api
#                                 # Else the QRZ_API_KEY environment variable, else qrzlog's
#                                 # ~/.config/qrzlog/qrzlog.ini.  Keep this file
#                                 # private:  chmod 600 ~/.config/jtcon/config.toml
# dir     = "~/.local/share/jtcon/qrz"
# keep    = 5                     # full downloads kept (one a day, UTC), each with
#                                 # the updates file the refreshes append to
# refresh_minutes = 15

# [inputs.lotw]                   # your LoTW QSLs, with the state LoTW credits for WAS
# enabled  = true
# username = "N0CALL"             # your LoTW login; else LOTW_USERNAME
# password = "secret"             # else LOTW_PASSWORD.  Keep this file private:
#                                 #   chmod 600 ~/.config/jtcon/config.toml
# dir      = "~/.local/share/jtcon/lotw"
# refresh_minutes = 60            # how often to fetch new QSLs

[filters]
# A station worked within this many days isn't wanted again for what that QSO
# covers (a 20m QSO doesn't hide 5BWAS on 40m), nor for any watchlist.
# suppress_worked_within_days = 5   # 0 = worked today only; -1 = never suppress
#
# Stations never shown or alerted on (W1ABC covers W1ABC/P too), unless they
# call you.  In the TUI, "ignore NN" or "ignore CALL" adds one for the session.
# ignore = ["W1AW", "K1ABC"]

# ── Wanted rules ───────────────────────────────────────────────────────────────
# Each [[wanted]] entry turns on one rule.  Without any, jtcon uses dxcc, cqz and
# country.  See them all with:  jtcon --list-rules
#
# Award rules (dxcc, cqz, ituz, country, was, 5bwas, grid) show ✅ confirmed,
# ❓ worked but unconfirmed, ❌ new; ❓ and ❌ make the station WANTED.
# confirm lists the confirmations that count (lotw, qrz, eqsl, card); an empty
# list means worked is enough.  Default: ["lotw"].
# A rule can be used twice with its own name, e.g. WAS by LoTW and by QRZ.

[[wanted]]
rule = "dxcc"

[[wanted]]
rule = "cqz"

[[wanted]]
rule = "country"

# [[wanted]]
# rule = "was"
#
# [[wanted]]
# rule    = "was"
# name    = "WAS-QRZ"
# confirm = ["qrz"]
#
# [[wanted]]
# rule = "5bwas"          # 5-Band WAS: the state on the current band

# [[wanted]]
# rule = "pota"

# [[wanted]]
# rule  = "callsigns"
# calls = ["K1ABC", "^VK0"]      # K1ABC: that station (and K1ABC/P); ^VK0: a pattern
# files = ["~/ham/wanted.txt"]   # and/or files: one regex per line, # for comments

# [[wanted]]
# rule   = "states"
# states = ["AK", "DE"]

# ── Actions ────────────────────────────────────────────────────────────────────

# [actions.highlight]             # colour wanted stations in WSJT-X's Band Activity
# enabled    = true
# background = "#ffa500"
# foreground = "#000000"

# [actions.ntfy]
# topic = "my-topic"              # push wanted alerts to ntfy.sh/my-topic

# [actions.script]
# on_wanted     = "~/bin/alert.sh"   # gets the alert text as its argument
# on_log_reload = "~/bin/upload.sh"  # gets the ADIF file paths as arguments

# [actions.json_log]
# file = "~/jtcon-spots.jsonl"    # one JSON line per CQ

# [actions.qrz]
# upload = false                  # true: send each QSO WSJT-X logs to your QRZ logbook
#                                 # (uses the [inputs.qrz] API key)
"""
