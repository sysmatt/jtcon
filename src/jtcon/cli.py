"""Command line: argument parsing and startup."""

import argparse
import os
import shlex
import socket
import subprocess
import sys
from datetime import date
from pathlib import Path

from jtcon import __version__
from jtcon.config import (CONFIG_FILE, CONFIG_TEMPLATE, RULES, ConfigError,
                          default_config_dir, list_rules, load_config, profile_from_config,
                          profile_path, show_config, Startup, write_private)


# ══════════════════════════════════════════════════════════════════════════════
#  Entry point
# ══════════════════════════════════════════════════════════════════════════════

_EPILOG = """\
examples:
  jtcon --wanted dxcc,was,pota        only these rules for this run
  jtcon --wanted WAS-ARRL,callsigns   a [[wanted]] name works as well as a rule
  jtcon --wanted none                 no rules: just show the decodes
  jtcon --wanted pota,callsigns:~/ham/wanted.txt+~/ham/club.txt
                                      RULE:VALUE gives a rule its files or list,
  jtcon --wanted was,states:AK+DE     several values joined with +
  jtcon --profile parks --scope all   profiles/parks.toml, checking every decode
  jtcon --show-config --wanted was    see what a run would use, without running
  jtcon --list-missing --wanted 5bwas the states and bands 5BWAS still needs
  jtcon --list-missing --json         every award rule's missing list, as JSON
  jtcon --edit-config --profile parks edit profiles/parks.toml (made from the
                                      config file if it doesn't exist yet)

lists in the config file (TOML):
  adif   = ["~/ham/old.adi", "/data/contest.adi"]
  states = ["AK", "DE"]
  proxy  = [2238, 2239]

jtcon --list-rules shows each rule's settings and the watchlist file format.
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jtcon",
        description="Monitor WSJT-X decodes via UDP with a prompt_toolkit TUI.  Settings come "
                    f"from {default_config_dir() / CONFIG_FILE} (see --init-config); "
                    "the options below override it for one run.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EPILOG,
    )

    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    cfg = parser.add_argument_group("configuration")
    cfg.add_argument("--config", metavar="FILE",
                     help=f"Config file to use instead of {CONFIG_FILE} in the config directory")
    cfg.add_argument("--profile", metavar="NAME",
                     help="Layer profiles/NAME.toml (next to the config file) on top of the "
                          "config; a path to a .toml file works too")
    cfg.add_argument("--show-config", action="store_true",
                     help="Print the effective configuration and exit")
    cfg.add_argument("--init-config", action="store_true",
                     help="Write a commented starter config file and exit")
    cfg.add_argument("--edit-config", action="store_true",
                     help="Open the config file in $VISUAL or $EDITOR, then check it; with "
                          "--profile, the profile (a new one starts as a copy of the config)")
    cfg.add_argument("--list-rules", action="store_true",
                     help="List the wanted rules and their settings, and exit")
    cfg.add_argument("--list-missing", action="store_true",
                     help="List what each award rule (dxcc, was, 5bwas, …) still needs — "
                          "new, and worked but unconfirmed — from the logs, and exit; "
                          "--wanted picks the rules")
    cfg.add_argument("--json", action="store_true",
                     help="With --list-missing: print JSON instead")

    run = parser.add_argument_group("overrides for this run")
    run.add_argument("--wanted", metavar="RULES",
                     help="Comma-separated rules or [[wanted]] names to use instead of the "
                          "configured list, e.g. dxcc,was,pota; RULE:VALUE gives a rule its "
                          "files or list (callsigns:a.txt+b.txt, callsigns:K1ABC+W1AW); "
                          "'none' for no rules "
                          f"(rules: {', '.join(RULES)})")
    run.add_argument("--scope", choices=("cq", "all"),
                     help="Check CQ decodes only, or all decodes")
    run.add_argument("--ignore", metavar="CALL", action="append",
                     help="Never show or alert on CALL (and its portable forms) unless it "
                          "calls you; repeatable, adds to [filters] ignore")
    run.add_argument("--port", type=int,
                     help="UDP port matching WSJT-X Settings → Reporting (default 2237)")
    run.add_argument("--save", metavar="FILE",
                     help="Append each CQ record as a JSON line to FILE")
    run.add_argument("--ui", choices=("classic", "textual", "gui"),
                     help="Front end: the classic screen, the new Textual one, or a desktop "
                          "window (gui, which needs the jtcon[gui] install)")
    run.add_argument("--mouse", action="store_const", const=True,
                     help="Mouse wheel scrolls the decode pane; hold Shift to select text")
    run.add_argument("--no-color", dest="color", action="store_const", const=False,
                     help="Disable ANSI colours in the decode output")
    run.add_argument("--debug", action="store_const", const=True,
                     help="Dump raw packet hex and parsed fields to the decode pane")
    return parser


def cli_overrides(args: argparse.Namespace) -> dict:
    """The command-line options as a config layer (only the ones given)."""
    layer: dict = {}

    def put(table, key, value):
        if value is not None:
            layer.setdefault(table, {})[key] = value

    put("udp", "port", args.port)
    put("scope", "decodes", args.scope)
    put("display", "mouse", args.mouse)
    put("display", "color", args.color)
    put("display", "debug", args.debug)
    put("display", "ui", args.ui)
    if args.save:
        layer["actions"] = {"json_log": {"file": args.save}}
    return layer


def cli_flags(args: argparse.Namespace) -> dict:
    """The option behind each setting the command line sets, as typed:
    {("udp", "port"): "--port 2238"}; ignore and wanted too."""
    flags = {}
    for keys, value, text in (
            (("udp", "port"), args.port, f"--port {args.port}"),
            (("scope", "decodes"), args.scope, f"--scope {args.scope}"),
            (("display", "mouse"), args.mouse, "--mouse"),
            (("display", "color"), args.color, "--no-color"),
            (("display", "debug"), args.debug, "--debug"),
            (("display", "ui"), args.ui, f"--ui {args.ui}"),
            (("actions", "json_log", "file"), args.save, f"--save {args.save}"),
            (("filters", "ignore"), args.ignore,
             " ".join(f"--ignore {c}" for c in args.ignore or [])),
            (("wanted",), args.wanted, f"--wanted {args.wanted}")):
        if value is not None:
            flags[keys] = text
    return flags


def startup(args: argparse.Namespace) -> Startup:
    return Startup(args.config, args.profile, cli_overrides(args), args.wanted,
                   args.ignore or [], cli_flags(args))


def _config_file(args: argparse.Namespace) -> Path:
    return Path(args.config).expanduser() if args.config else default_config_dir() / CONFIG_FILE


def _init_config(path: Path) -> int:
    if path.exists():
        print(f"jtcon: {path} already exists; not overwriting it", file=sys.stderr)
        return 1
    write_private(path, CONFIG_TEMPLATE)
    print(f"Wrote {path}")
    return 0


def _editor() -> list:
    """The user's editor command, from $VISUAL or $EDITOR ("code -w" works)."""
    for var in ("VISUAL", "EDITOR"):
        value = os.environ.get(var, "").strip()
        if value:
            return shlex.split(value)
    return []


def _edit_config(args: argparse.Namespace) -> int:
    """Open the config file (or, with --profile, the profile) in the user's
    editor, making it first if needed; then check the result."""
    editor = _editor()
    if not editor:
        print("jtcon: set VISUAL or EDITOR to your editor first, e.g.  export EDITOR=nano",
              file=sys.stderr)
        return 1
    main_file = _config_file(args)
    if not main_file.exists():
        write_private(main_file, CONFIG_TEMPLATE)
        print(f"Wrote a starter config: {main_file}")
    target = main_file
    if args.profile:
        target = profile_path(args.profile, main_file)
        if not target.exists():
            write_private(target, profile_from_config(
                main_file.read_text(encoding="utf-8"), args.profile, main_file.name,
                date.today().isoformat()))
            print(f"Made profile {target} from {main_file.name}")
    try:
        status = subprocess.call([*editor, str(target)])
    except OSError as exc:
        print(f"jtcon: can't run the editor {editor[0]!r}: {exc}", file=sys.stderr)
        return 1
    if status != 0:
        print(f"jtcon: the editor exited with status {status}", file=sys.stderr)
    try:
        load_config(args.config, args.profile)
    except ConfigError as exc:
        print(f"jtcon: config error: {exc}", file=sys.stderr)
        print(f"Fix it with:  jtcon --edit-config{_edit_args(args)}", file=sys.stderr)
        return 2
    print(f"config OK: {target}")
    return 0


def _edit_args(args: argparse.Namespace) -> str:
    """The --config/--profile options to repeat in a hint, quoted for the shell."""
    out = ""
    if args.config:
        out += f" --config {shlex.quote(args.config)}"
    if args.profile:
        out += f" --profile {shlex.quote(args.profile)}"
    return out


def _list_missing(cfg, as_json: bool) -> int:
    from jtcon.core.missing import run
    def log(text, **_):
        print(text, file=sys.stderr)
    try:
        print(run(cfg, log, as_json), end="")
    except FileNotFoundError as exc:
        print(f"jtcon: ADIF file not found: {exc}", file=sys.stderr)
        return 1
    return 0


def bind_udp(cfg) -> socket.socket:
    """The socket WSJT-X sends to.  Shared with other listeners (GridTracker,
    and the next Engine when the window reloads its config)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except AttributeError:
        pass
    try:
        sock.bind((cfg.udp.host, cfg.udp.port))
    except OSError:
        sock.close()
        raise
    return sock


def main(argv: list | None = None) -> None:
    args = build_parser().parse_args(argv)

    if args.list_rules:
        print(list_rules())
        sys.exit(0)
    if args.json and not args.list_missing:
        print("jtcon: --json goes with --list-missing", file=sys.stderr)
        sys.exit(2)
    if args.init_config:
        sys.exit(_init_config(_config_file(args)))
    if args.edit_config:
        sys.exit(_edit_config(args))

    try:
        cfg = startup(args).load()
    except ConfigError as exc:
        print(f"jtcon: config error: {exc}", file=sys.stderr)
        sys.exit(2)
    if args.show_config:
        print(show_config(cfg), end="")
        sys.exit(0)
    if args.list_missing:
        sys.exit(_list_missing(cfg, args.json))

    if cfg.display.ui == "gui":
        from jtcon.gui import missing
        problem = missing()
        if problem:
            print(problem, file=sys.stderr)
            sys.exit(1)

    from jtcon.core.engine import Engine

    # ── UDP sockets (must bind before TUI starts so the port is held) ─────────
    sock = bind_udp(cfg)
    tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)

    # ── Launch TUI — all remaining startup happens inside, logged to the pane ─
    # (each front end's toolkit is imported only when it runs)
    if cfg.display.ui == "gui":
        from jtcon.gui.app import JtconGui
        # File › Reload config reads the config again with this command line.
        tui = JtconGui(Engine(cfg, sock, tx_sock), startup=startup(args))
    elif cfg.display.ui == "textual":
        from jtcon.tui.textual_app import JtconTextual
        tui = JtconTextual(Engine(cfg, sock, tx_sock))
    else:
        from jtcon.tui.app import JtconTUI
        tui = JtconTUI(Engine(cfg, sock, tx_sock))
    try:
        status = tui.run()
    finally:
        sock.close()
        tx_sock.close()
    sys.exit(status)
