"""What the desktop is doing: focused app, idle time, screen lock (GNOME)."""
import ast
import json
import re
import subprocess


def _call(dest, path, method):
    try:
        r = subprocess.run(["gdbus", "call", "--session", "--dest", dest, "--object-path", path,
                            "--method", method], capture_output=True, text=True, timeout=2)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def idle_seconds():
    out = _call("org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
                "org.gnome.Mutter.IdleMonitor.GetIdletime")
    m = re.search(r"uint64 (\d+)", out or "")
    return int(m.group(1)) / 1000 if m else 0.0


def locked():
    return (_call("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver",
                  "org.gnome.ScreenSaver.GetActive") or "").startswith("(true")


def focus():
    """(app id, window title) of the focused window, or None if the extension isn't running."""
    out = _call("org.gnome.Shell", "/org/gazlabs/GazDeckFocus", "org.gazlabs.GazDeckFocus.Get")
    if not out:
        return None
    try:
        d = json.loads(ast.literal_eval(out)[0])
        return str(d.get("app", "")), str(d.get("title", ""))
    except Exception:
        return None


def match_profile(profiles, app, title):
    """First profile with a rule found in the app id (or in the title, for title: rules)."""
    for name, p in profiles.items():
        for rule in p.get("apps") or []:
            rule = str(rule).strip().lower()
            if rule.startswith("title:"):
                word, hay = rule[6:].strip(), title.lower()
            else:
                word, hay = rule, app.lower()
            if word and word in hay:
                return name
    return None
