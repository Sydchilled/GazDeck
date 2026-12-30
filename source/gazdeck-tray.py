#!/usr/bin/python3
"""GazDeck tray icon - status and quick menu (system Python, needs GTK + AppIndicator)."""
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    gi.require_version("AppIndicator3", "0.1")
    from gi.repository import AppIndicator3 as AppIndicator
from gi.repository import GLib, Gtk

HERE = Path(__file__).resolve().parent
URL = "http://127.0.0.1:8765"

ind = AppIndicator.Indicator.new_with_path(
    "gazdeck", "gazdeck-tray-off", AppIndicator.IndicatorCategory.APPLICATION_STATUS, str(HERE))
ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
ind.set_title("GazDeck")

menu = Gtk.Menu()
status_item = Gtk.MenuItem(label="GazDeck: checking...")
status_item.set_sensitive(False)
menu.append(status_item)
menu.append(Gtk.SeparatorMenuItem())


def add(label, fn):
    it = Gtk.MenuItem(label=label)
    it.connect("activate", lambda _w: fn())
    menu.append(it)


def open_ui():
    subprocess.Popen(["xdg-open", URL])


def restart():
    subprocess.Popen(["systemctl", "--user", "restart", "gazdeck"])


def quit_all():
    subprocess.run(["systemctl", "--user", "stop", "gazdeck"])
    Gtk.main_quit()


add("Open GazDeck", open_ui)
add("Restart GazDeck", restart)
menu.append(Gtk.SeparatorMenuItem())
add("Quit GazDeck", quit_all)
menu.show_all()
ind.set_menu(menu)


def poll():
    try:
        info = json.load(urllib.request.urlopen(URL + "/api/info", timeout=1))
        if info.get("connected"):
            status_item.set_label("Stream Deck connected")
            ind.set_icon_full("gazdeck-tray", "GazDeck")
        else:
            status_item.set_label("Stream Deck not found - check USB")
            ind.set_icon_full("gazdeck-tray-off", "GazDeck")
    except Exception:
        status_item.set_label("GazDeck app not running")
        ind.set_icon_full("gazdeck-tray-off", "GazDeck")
    return True


poll()
GLib.timeout_add_seconds(3, poll)
Gtk.main()
sys.exit(0)
