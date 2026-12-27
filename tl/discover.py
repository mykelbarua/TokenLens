"""Locate agent databases and the Codex rollout root without reading logs."""
import glob
import os


def _home(home=None):
    return home or os.environ.get("TOKENLENS_HOME") or os.path.expanduser("~")


def _dedup(paths):
    seen = set()
    out = []
    for p in paths:
        rp = os.path.realpath(p)
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out


def hermes_dbs(home=None):
    """~/.hermes/state.db plus any profile DBs (hidden/.deleted dirs skipped)."""
    home = _home(home)
    out = []
    main = os.path.join(home, ".hermes", "state.db")
    if os.path.exists(main):
        out.append(main)
    for p in sorted(glob.glob(os.path.join(home, ".hermes", "profiles", "*", "state.db"))):
        if "/.deleted/" not in p:
            out.append(p)
    return _dedup(out)


def zcode_dbs(home=None):
    home = _home(home)
    p = os.path.join(home, ".zcode", "cli", "db", "db.sqlite")
    return [p] if os.path.exists(p) else []


def opencode_dbs(home=None):
    """All *.db under the two known OpenCode data dirs (main + legacy leftovers)."""
    home = _home(home)
    out = []
    for d in (os.path.join(home, ".local", "share", "opencode"),
              os.path.join(home, ".config", "opencode")):
        out.extend(sorted(glob.glob(os.path.join(d, "*.db"))))
    return _dedup(out)


def codex_home(home=None):
    # An explicitly isolated home (including tests) must never leak into the
    # user's real Codex data via an inherited environment variable.
    if not home and not os.environ.get('TOKENLENS_HOME') and os.getenv('CODEX_HOME'):
        return os.path.abspath(os.path.expanduser(os.environ['CODEX_HOME']))
    return os.path.join(_home(home), '.codex')


def has_rollout_dirs(root):
    return any(os.path.isdir(os.path.join(root, subdir))
               for subdir in ('sessions', 'archived_sessions'))


def all_sources(home=None):
    """[(agent, path), ...] in scan order."""
    srcs = [("hermes", p) for p in hermes_dbs(home)]
    srcs += [("zcode", p) for p in zcode_dbs(home)]
    srcs += [("opencode", p) for p in opencode_dbs(home)]
    root = codex_home(home)
    if has_rollout_dirs(root):
        srcs.append(('codex', root))
    return srcs


def expected_but_missing(home=None):
    """Canonical paths that were NOT found (informational, for doctor)."""
    root = codex_home(home)
    home = _home(home)
    out = []
    if not has_rollout_dirs(root):
        out.append(('codex', root, 'no sessions or archived_sessions directory'))
    hmain = os.path.join(home, ".hermes", "state.db")
    if not os.path.exists(hmain):
        out.append(("hermes", hmain, "not found"))
    if not glob.glob(os.path.join(home, ".hermes", "profiles", "*", "state.db")):
        out.append(("hermes", os.path.join(home, ".hermes", "profiles", "*", "state.db"),
                    "no profile DBs (glob empty)"))
    z = os.path.join(home, ".zcode", "cli", "db", "db.sqlite")
    if not os.path.exists(z):
        out.append(("zcode", z, "not found"))
    for d in (os.path.join(home, ".local", "share", "opencode"),
              os.path.join(home, ".config", "opencode")):
        if not os.path.isdir(d) or not glob.glob(os.path.join(d, "*.db")):
            out.append(("opencode", os.path.join(d, "*.db"), "no DB files"))
    return out
