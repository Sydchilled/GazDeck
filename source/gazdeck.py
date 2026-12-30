#!/usr/bin/env python3
"""GazDeck v5 - Stream Deck app for Linux. Config page: http://127.0.0.1:8765"""
import base64
import configparser
import copy
import glob
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import sys
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE_DIR = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE_DIR), str(HERE_DIR / "vendor")]

from PIL import Image, ImageColor, ImageDraw, ImageFont

import desk
import obs

VERSION = "5.1"

HOME = Path.home()
HERE = Path(__file__).resolve().parent
CFG_DIR = HOME / ".config/gazdeck"
CFG_FILE = CFG_DIR / "config.json"
BACKUP_DIR = CFG_DIR / "backups"
ICON_DIR = CFG_DIR / "icons"
CACHE = HOME / ".cache/gazdeck"
PACKS = HERE / "packs" if (HERE / "packs").is_dir() else HOME / ".local/share/gazdeck/packs"
PORT = 8765
REMOTE_PORT = 8766
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
EMOJI_FONT = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"
DEFAULT_COLOUR = "#1e3a5f"
DOUBLE_TAP_S = 0.3

lock = threading.RLock()
dirty = threading.Event()
deck_info = {"connected": False, "rows": 3, "cols": 5}
DECK = None

# ================================================================ config

def new_profile():
    return {"pages": {"main": {"name": "Main", "keys": {}}}}


def default_cfg():
    return {"version": 4, "brightness": 60, "current": "Default",
            "profiles": {"Default": new_profile()}, "remote": {"enabled": False, "token": ""}}


def migrate(c):
    """Turn a v1/v2 config (flat list of keys) into profiles."""
    if isinstance(c.get("profiles"), dict) and c["profiles"]:
        return c
    keys = {}
    for i, k in enumerate(c.get("keys", [])):
        if not isinstance(k, dict):
            continue
        label, cmd, icon = k.get("label", ""), k.get("command", ""), k.get("icon", "")
        if not (label or cmd or icon):
            continue
        keys[str(i)] = {"toggle": False, "states": [{
            "title": label, "bg": k.get("colour") or DEFAULT_COLOUR, "icon": icon,
            "action": {"type": "command", "cmd": cmd} if cmd else {"type": "none"}}]}
    p = new_profile()
    p["pages"]["main"]["keys"] = keys
    return {"version": 4, "brightness": int(c.get("brightness", 60)),
            "current": "Default", "profiles": {"Default": p}}


def refs(obj, out):
    if isinstance(obj, dict):
        if obj.get("type") == "folder" and obj.get("page"):
            out.add(obj["page"])
        for v in obj.values():
            refs(v, out)
    elif isinstance(obj, list):
        for v in obj:
            refs(v, out)


def prune(profile):
    pages = profile["pages"]
    keep, todo = {"main"}, ["main"]
    while todo:
        out = set()
        refs(pages.get(todo.pop(), {}).get("keys", {}), out)
        for r in out:
            if r in pages and r not in keep:
                keep.add(r)
                todo.append(r)
    for pid in list(pages):
        if pid not in keep:
            del pages[pid]


def validate(c):
    if not isinstance(c, dict) or not isinstance(c.get("profiles"), dict) or not c["profiles"]:
        raise ValueError("No profiles")
    for name, p in c["profiles"].items():
        if not isinstance(p, dict) or not isinstance(p.get("pages"), dict) or "main" not in p["pages"]:
            raise ValueError("Profile %s is broken" % name)
        for pg in p["pages"].values():
            if not isinstance(pg.get("keys"), dict):
                raise ValueError("Bad page")
        prune(p)
    c["brightness"] = max(0, min(100, int(c.get("brightness", 60))))
    if c.get("current") not in c["profiles"]:
        c["current"] = next(iter(c["profiles"]))
    rem = c.get("remote") if isinstance(c.get("remote"), dict) else {}
    rem = {"enabled": bool(rem.get("enabled")), "token": str(rem.get("token") or "")}
    if rem["enabled"] and not rem["token"]:
        rem["token"] = secrets.token_urlsafe(18)
    c["remote"] = rem

    def part(key, defaults):
        cur = c.get(key) if isinstance(c.get(key), dict) else {}
        c[key] = {**defaults, **cur}
    part("auto", {"default": "Default"})
    part("dim", {"idle_min": 5, "idle_level": 10, "lock": True})
    part("obs", {"host": "127.0.0.1", "port": 4455, "password": ""})
    for p in c["profiles"].values():
        apps = p.get("apps")
        p["apps"] = [str(a).strip() for a in apps if str(a).strip()] if isinstance(apps, list) else []
    c["version"] = 5
    return c


def load_cfg():
    try:
        return validate(migrate(json.loads(CFG_FILE.read_text())))
    except Exception:
        return validate(default_cfg())


def make_backup(data):
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        files = sorted(BACKUP_DIR.glob("config-*.json"))
        if files and (time.time() - files[-1].stat().st_mtime < 300 or files[-1].read_text() == data):
            return
        newf = BACKUP_DIR / time.strftime("config-%Y%m%d-%H%M%S.json")
        newf.write_text(data)
        os.chmod(newf, 0o600)
        for f in files[:-49]:
            f.unlink()
    except Exception:
        pass


def write_cfg():
    CFG_DIR.mkdir(parents=True, exist_ok=True)
    data = json.dumps(cfg, indent=1, ensure_ascii=False)
    tmp = CFG_FILE.with_suffix(".tmp")
    tmp.write_text(data)
    os.chmod(tmp, 0o600)
    tmp.replace(CFG_FILE)
    make_backup(data)


cfg = load_cfg()
view = {"profile": cfg["current"], "nav": ["main"]}
tstate = {}
render_ver = [0]


def save_cfg(new):
    global cfg
    new = validate(new)
    with lock:
        cfg = new
        if view["profile"] not in cfg["profiles"]:
            view.update(profile=cfg["current"], nav=["main"])
        write_cfg()
    apply_remote()
    dirty.set()


def cur_profile():
    return cfg["profiles"].get(view["profile"]) or next(iter(cfg["profiles"].values()))


def cur_page():
    p = cur_profile()
    pg = p["pages"].get(view["nav"][-1])
    if pg is None:
        view["nav"] = ["main"]
        pg = p["pages"]["main"]
    return pg

# ================================================================ icons / drawing

def svg_to_png(path):
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / (hashlib.md5(path.encode()).hexdigest() + ".png")
    if not out.exists():
        try:
            subprocess.run(["rsvg-convert", "-w", "128", "-h", "128", "-a", "-o", str(out), path],
                           check=True, timeout=10, capture_output=True)
        except Exception:
            return None
    return str(out)


def pack_file(icon):
    """pack:mdi/name or pack:brand/name -> svg path (or None if the pack isn't installed)."""
    try:
        kind, name = icon[5:].split("/", 1)
        if not re.fullmatch(r"[a-z0-9_.-]+", name):
            return None
        p = PACKS / {"mdi": "mdi", "brand": "brands"}[kind] / (name + ".svg")
        return p if p.exists() else None
    except Exception:
        return None


def tint_svg_png(path, tint):
    svg = Path(path).read_text(encoding="utf-8")
    svg = svg.replace("<svg ", '<svg fill="%s" ' % tint, 1)
    out = subprocess.run(["rsvg-convert", "-w", "128", "-h", "128", "-a"], input=svg.encode(),
                         capture_output=True, timeout=10, check=True).stdout
    return Image.open(io.BytesIO(out)).convert("RGBA")


@lru_cache(maxsize=1024)
def _load_icon(icon, tint="#ffffff"):
    try:
        if icon.startswith("pack:"):
            p = pack_file(icon)
            return tint_svg_png(p, colour_ok(tint, "#ffffff")) if p else None
        if icon.startswith("emoji:"):
            font = ImageFont.truetype(EMOJI_FONT, 109)
            cv = Image.new("RGBA", (170, 150), (0, 0, 0, 0))
            ImageDraw.Draw(cv).text((10, 5), icon[6:], font=font, embedded_color=True)
            bb = cv.getbbox()
            return cv.crop(bb) if bb else None
        if icon.startswith("file:"):
            p = icon[5:]
            if p.lower().endswith(".svg"):
                p = svg_to_png(p)
                if not p:
                    return None
            return Image.open(p).convert("RGBA")
    except Exception:
        return None
    return None


def load_icon(icon, tint="#ffffff"):
    im = _load_icon(icon, tint) if icon else None
    return im.copy() if im else None


def get_font(size):
    try:
        return ImageFont.truetype(FONT, max(6, int(size)))
    except Exception:
        return ImageFont.load_default()


def colour_ok(c, fallback):
    try:
        ImageColor.getrgb(c)
        return c
    except Exception:
        return fallback


def lum(c):
    r, g, b = ImageColor.getrgb(c)[:3]
    return (r * 299 + g * 587 + b * 114) / 1000


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


STATE_DEF = {"title": "", "titlePos": "bottom", "titleSize": 12, "titleColour": "#ffffff",
             "showTitle": True, "bg": DEFAULT_COLOUR, "icon": "", "action": {"type": "none"}}
# (material icon, emoji fallback if the icon pack isn't installed)
TYPE_ICONS = {"command": ("rocket-launch", "🚀"), "website": ("web", "🌐"), "hotkey": ("keyboard", "🎹"),
              "text": ("form-textbox", "📝"), "folder": ("folder", "📁"),
              "profile": ("account-switch", "👥"), "multi": ("play-box-multiple", "⚡"),
              "brightness": ("brightness-6", "🔆"), "delay": ("timer-sand", "⏳"),
              "http": ("api", "🌐"), "ssh": ("console-network", "💻"),
              "ha": ("home-assistant", "🏠"), "mqtt": ("transit-connection-variant", "📡"),
              "wol": ("power", "🔌"), "obs": ("video", "🎥")}
MEDIA_ICONS = {"playpause": ("play-pause", "🎵"), "next": ("skip-next", "⏩"),
               "prev": ("skip-previous", "⏪"), "volup": ("volume-plus", "🔊"),
               "voldown": ("volume-minus", "🔉"), "mute": ("volume-off", "🔇"),
               "micmute": ("microphone-off", "🎤")}
SYSTEM_ICONS = {"lock": ("lock", "🔒"), "sleep": ("power-sleep", "😴")}


def default_icon(a):
    t = a.get("type")
    if t == "media":
        pair = MEDIA_ICONS.get(a.get("what"))
    elif t == "system":
        pair = SYSTEM_ICONS.get(a.get("what"))
    else:
        pair = TYPE_ICONS.get(t)
    if not pair:
        return ""
    mdi = "pack:mdi/" + pair[0]
    return mdi if pack_file(mdi) else "emoji:" + pair[1]


def live_bg(l, res):
    """Colour override for live keys (warning / alarm)."""
    if not res or not isinstance(l, dict):
        return None
    if res.get("active"):
        return "#a01818"
    n = res.get("num")
    try:
        if l.get("crit") not in (None, "") and n is not None and n >= float(l["crit"]):
            return "#a01818"
        if l.get("warn") not in (None, "") and n is not None and n >= float(l["warn"]):
            return "#b36b00"
    except (TypeError, ValueError):
        pass
    if l.get("alertDown", l.get("type") in ("ping", "http")) and not res.get("ok", True):
        return "#a01818"
    return None


def render_state(st, size=72, live=None, pressed=False):
    """Draw one key. Used for the real deck, the web preview and the phone remote."""
    s = size / 72
    st = {**STATE_DEF, **(st if isinstance(st, dict) else {})}
    a = st["action"] if isinstance(st["action"], dict) else {}
    icon = st["icon"]
    if icon == "none":
        icon = ""
    elif not icon:
        icon = default_icon(a)
    title = str(st["title"]) if st["showTitle"] else ""
    lv = st.get("live") if isinstance(st.get("live"), dict) and st["live"].get("type") else None
    if lv:
        title = (title or "{value}").replace("{value}", str(live["value"]) if live else "…")
    if not (title or icon):
        return Image.new("RGB", (size, size), "black")
    bg = colour_ok(st["bg"], DEFAULT_COLOUR)
    if lv and live:
        bg = live_bg(lv, live) or bg
    img = Image.new("RGB", (size, size), bg)
    bg2 = st.get("bg2")
    if bg2 and colour_ok(bg2, None):
        grad = Image.linear_gradient("L").resize((size, size))
        img = Image.composite(Image.new("RGB", (size, size), bg2), img, grad)
    d = ImageDraw.Draw(img)
    pos = st["titlePos"] if st["titlePos"] in ("top", "middle", "bottom") else "bottom"
    ic = load_icon(icon, colour_ok(str(st.get("iconColour") or "#ffffff"), "#ffffff"))
    if ic:
        box = int((44 if title and pos != "middle" else 60) * s)
        ic.thumbnail((box, box), Image.LANCZOS)
        x = (size - ic.width) // 2
        if title and pos == "bottom":
            y = int(4 * s)
        elif title and pos == "top":
            y = size - ic.height - int(4 * s)
        else:
            y = (size - ic.height) // 2
        img.paste(ic, (x, y), ic)
    if title:
        fsz = num(st["titleSize"], 12)
        tc = colour_ok(st["titleColour"], "#ffffff")
        font = get_font(fsz * s)
        while fsz > 6 and d.multiline_textbbox((0, 0), title, font=font, align="center")[2] > size - 6 * s:
            fsz -= 1
            font = get_font(fsz * s)
        xy, anchor = {"top": ((size / 2, 3 * s), "ma"), "bottom": ((size / 2, size - 3 * s), "md"),
                      "middle": ((size / 2, size / 2), "mm")}[pos]
        kw = {}
        if ic and pos == "middle":
            kw = {"stroke_width": max(1, int(s)), "stroke_fill": "black" if lum(tc) > 150 else "white"}
        d.multiline_text(xy, title, font=font, anchor=anchor, align="center", fill=tc, **kw)
    bc, bw = st.get("border"), num(st.get("borderW"), 0)
    if bc and bw > 0 and colour_ok(bc, None):
        d.rectangle([0, 0, size - 1, size - 1], outline=bc, width=max(1, int(bw * s)))
    rad = num(st.get("radius"), 0)
    if rad > 0:
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=int(rad * s), fill=255)
        out = Image.new("RGB", (size, size), "black")
        out.paste(img, (0, 0), mask)
        img = out
    if pressed:
        img = Image.blend(img, Image.new("RGB", (size, size), "black"), 0.45)
    return img


def render_back(size=72):
    s = size / 72
    img = Image.new("RGB", (size, size), "#222222")
    d = ImageDraw.Draw(img)
    d.polygon([(14 * s, 30 * s), (34 * s, 16 * s), (34 * s, 25 * s), (58 * s, 25 * s),
               (58 * s, 35 * s), (34 * s, 35 * s), (34 * s, 44 * s)], fill="white")
    d.text((size / 2, size - 8 * s), "Back", font=get_font(11 * s), anchor="mm", fill="white")
    return img


def png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()

# ================================================================ live data engine

live_cache, live_wanted, live_busy = {}, {}, set()
_pool = ThreadPoolExecutor(max_workers=6)
_cpu_prev = {}


def spec_key(l):
    """Cache key for a live spec (thresholds and colours don't affect what is fetched)."""
    s = {k: v for k, v in l.items() if k not in ("warn", "crit", "alertDown")}
    return json.dumps(s, sort_keys=True)


def want(l):
    if not isinstance(l, dict) or not l.get("type"):
        return None
    k = spec_key(l)
    live_wanted[k] = time.time()
    return live_cache.get(k)


def live_for(st):
    lv = st.get("live") if isinstance(st, dict) else None
    if not isinstance(lv, dict) or not lv.get("type"):
        return None
    a = st.get("action")
    if lv["type"] == "obs" and not lv.get("name") and isinstance(a, dict) and a.get("name"):
        lv = {**lv, "name": a["name"]}
    return want(lv) or {"value": "…", "ok": True, "num": None}


def to_num(s):
    m = re.search(r"-?\d+(\.\d+)?", s or "")
    return float(m.group(0)) if m else None


def read_temp():
    vals = []
    for p in glob.glob("/sys/class/thermal/thermal_zone*/temp") + glob.glob("/sys/class/hwmon/hwmon*/temp*_input"):
        try:
            vals.append(int(Path(p).read_text()) / 1000)
        except Exception:
            pass
    vals = [v for v in vals if 0 < v < 130]
    if not vals:
        raise RuntimeError("no temperature sensor")
    return max(vals)


def fetch_live(l):
    t = l.get("type")
    if t == "clock":
        tz = None
        if l.get("tz"):
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(l["tz"])
        return {"value": datetime.now(tz).strftime(l.get("fmt") or "%H:%M"), "ok": True, "num": None}
    if t == "command":
        r = subprocess.run(l.get("cmd", ""), shell=True, capture_output=True, text=True, cwd=str(HOME),
                           timeout=num(l.get("timeout"), 5) or 5, env=gui_env())
        out = (r.stdout.strip().splitlines() or [""])[0][:40]
        return {"value": out, "ok": r.returncode == 0, "num": to_num(out)}
    if t == "cpu":
        parts = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:]))
        idle, total = parts[3] + parts[4], sum(parts)
        prev = _cpu_prev.get("v")
        _cpu_prev["v"] = (idle, total)
        pct = 0.0
        if prev and total - prev[1] > 0:
            pct = 100 * (1 - (idle - prev[0]) / (total - prev[1]))
        return {"value": str(round(pct)), "ok": True, "num": pct}
    if t == "mem":
        mi = {ln.split(":")[0]: int(ln.split()[1]) for ln in Path("/proc/meminfo").read_text().splitlines()}
        pct = 100 * (1 - mi["MemAvailable"] / mi["MemTotal"])
        return {"value": str(round(pct)), "ok": True, "num": pct}
    if t == "temp":
        v = read_temp()
        return {"value": str(round(v)), "ok": True, "num": v}
    if t == "disk":
        u = shutil.disk_usage(l.get("path") or "/")
        pct = 100 * u.used / u.total
        return {"value": str(round(pct)), "ok": True, "num": pct}
    if t == "ping":
        host = str(l.get("host", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9._:-]+", host) or host.startswith("-"):
            raise ValueError("bad host")
        r = subprocess.run(["ping", "-c", "1", "-W", "1", host], capture_output=True, text=True, timeout=4)
        m = re.search(r"time[=<]([\d.]+)", r.stdout)
        if r.returncode == 0 and m:
            return {"value": "%dms" % round(float(m.group(1))), "ok": True, "num": float(m.group(1))}
        return {"value": "DOWN", "ok": False, "num": None}
    if t == "http":
        try:
            req = urllib.request.Request(l.get("url", ""), headers={"User-Agent": "GazDeck"})
            code = urllib.request.urlopen(req, timeout=4).status
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception:
            return {"value": "DOWN", "ok": False, "num": None}
        return {"value": str(code), "ok": code < 400, "num": float(code)}
    if t == "obs":
        try:
            text, active = obs.state(cfg["obs"], l.get("what") or "record", l.get("name", ""))
        except Exception:
            return {"value": "no OBS", "ok": True, "num": None, "active": False}
        return {"value": text[:12], "ok": True, "num": None, "active": active}
    raise ValueError("unknown live type")


def run_fetch(key, l):
    try:
        res = fetch_live(l)
    except Exception:
        res = {"value": "ERR", "ok": False, "num": None}
    res["ts"] = time.time()
    old = live_cache.get(key)
    live_cache[key] = res
    live_busy.discard(key)
    if not old or old["value"] != res["value"] or old["ok"] != res["ok"] \
            or old.get("active") != res.get("active"):
        dirty.set()


def want_visible_page():
    """Keep live specs for the keys on screen fresh."""
    with lock:
        for k in cur_page()["keys"].values():
            if not isinstance(k, dict):
                continue
            for st in k.get("states") or []:
                if isinstance(st, dict) and isinstance(st.get("live"), dict):
                    live_for(st)
            if isinstance(k.get("sync"), dict) and k["sync"].get("cmd"):
                want(sync_spec(k["sync"]))


def live_loop():
    while True:
        try:
            want_visible_page()
            now = time.time()
            for key, ts in list(live_wanted.items()):
                if now - ts > 15:
                    live_wanted.pop(key, None)
                    continue
                l = json.loads(key)
                default = (1 if "%S" in (l.get("fmt") or "") else 2) if l.get("type") == "clock" else 5
                interval = max(0.5, num(l.get("interval"), default) or default)
                c = live_cache.get(key)
                if (not c or now - c["ts"] >= interval) and key not in live_busy:
                    live_busy.add(key)
                    _pool.submit(run_fetch, key, l)
        except Exception as e:
            print("live loop:", e, flush=True)
        time.sleep(0.5)


def sync_spec(sync):
    return {"type": "command", "cmd": sync.get("cmd", ""), "interval": sync.get("interval") or 5, "timeout": 3}


def force_refresh(spec):
    c = live_cache.get(spec_key(spec))
    if c:
        c["ts"] = 0


def state_index(k, i):
    n = len(k.get("states") or [1])
    if not (k.get("toggle") and n > 1):
        return 0
    sync = k.get("sync")
    if isinstance(sync, dict) and sync.get("cmd"):
        c = want(sync_spec(sync))
        if c:
            on = bool(c["ok"]) != bool(sync.get("invert"))
            return 1 if on else 0
    return min(tstate.get((view["profile"], view["nav"][-1], i), 0), n - 1)

# ================================================================ library

def P(group, name, icon, bg, action, title=None, extra=None):
    return {"group": group, "name": name, "icon": icon, "bg": bg, "action": action,
            "title": name if title is None else title, "extra": extra or {}}


G, D = "#2b2f36", DEFAULT_COLOUR
BIG = {"titlePos": "middle", "titleSize": 22}
NONE = {"type": "none"}
PRESETS = [
    P("Actions", "Open app / command", "", D, {"type": "command", "cmd": ""}, ""),
    P("Actions", "Website", "", D, {"type": "website", "url": "https://"}, ""),
    P("Actions", "Hotkey", "", D, {"type": "hotkey", "keys": ""}, ""),
    P("Actions", "Type text", "", D, {"type": "text", "text": "", "mode": "ctrl+v", "enter": False}, ""),
    P("Actions", "Multi action", "", D, {"type": "multi", "actions": []}, ""),
    P("Actions", "Folder", "", "#3a3f48", {"type": "folder", "page": ""}, "Folder"),
    P("Actions", "Switch profile", "", D, {"type": "profile", "name": ""}, ""),
    P("Network", "HTTP request", "", D, {"type": "http", "url": "http://", "method": "GET", "headers": "", "body": ""}, ""),
    P("Network", "SSH command", "", D, {"type": "ssh", "host": "", "cmd": ""}, ""),
    P("Network", "Home Assistant", "", D, {"type": "ha", "url": "http://homeassistant.local:8123", "token": "",
                                         "service": "light.toggle", "entity": "", "data": ""}, ""),
    P("Network", "MQTT publish", "", D, {"type": "mqtt", "host": "", "port": 1883, "topic": "", "payload": ""}, ""),
    P("Network", "Wake on LAN", "", D, {"type": "wol", "mac": ""}, ""),
    P("Live", "Clock", "none", D, NONE, "{value}", {"live": {"type": "clock", "fmt": "%H:%M"}, **BIG}),
    P("Live", "UTC clock", "none", D, NONE, "{value}\nUTC", {"live": {"type": "clock", "fmt": "%H:%M", "tz": "UTC"}, "titlePos": "middle", "titleSize": 20}),
    P("Live", "Date", "none", D, NONE, "{value}", {"live": {"type": "clock", "fmt": "%a\n%d %b"}, "titlePos": "middle", "titleSize": 18}),
    P("Live", "CPU load", "none", D, NONE, "CPU\n{value}%", {"live": {"type": "cpu", "warn": 70, "crit": 90}, **BIG}),
    P("Live", "Memory", "none", D, NONE, "RAM\n{value}%", {"live": {"type": "mem", "warn": 80, "crit": 92}, **BIG}),
    P("Live", "CPU temp", "none", D, NONE, "Temp\n{value}°C", {"live": {"type": "temp", "warn": 70, "crit": 85}, **BIG}),
    P("Live", "Disk used", "none", D, NONE, "Disk\n{value}%", {"live": {"type": "disk", "path": "/", "warn": 80, "crit": 90}, **BIG}),
    P("Live", "Ping host", "none", D, NONE, "Ping\n{value}", {"live": {"type": "ping", "host": "1.1.1.1"}, **BIG}),
    P("Live", "Website up", "none", D, NONE, "Site\n{value}", {"live": {"type": "http", "url": "https://gazlabs.co.uk"}, **BIG}),
    P("Live", "Command output", "none", D, NONE, "{value}", {"live": {"type": "command", "cmd": "uptime -p", "interval": 10}, **BIG}),
    P("OBS", 'Record', "", G, {"type": "obs", "what": 'record', "name": ""}, 'REC\n{value}',
      {"live": {"type": "obs", "what": 'record', "name": "", "interval": 1}}),
    P("OBS", 'Pause recording', "", G, {"type": "obs", "what": 'pause', "name": ""}, 'PAUSE\n{value}',
      {"live": {"type": "obs", "what": 'pause', "name": "", "interval": 1}}),
    P("OBS", 'Stream', "", G, {"type": "obs", "what": 'stream', "name": ""}, 'STREAM\n{value}',
      {"live": {"type": "obs", "what": 'stream', "name": "", "interval": 1}}),
    P("OBS", 'Switch scene', "", G, {"type": "obs", "what": 'scene', "name": ""}, 'SCENE\n{value}',
      {"live": {"type": "obs", "what": 'scene', "name": "", "interval": 1}}),
    P("OBS", 'Mute source', "", G, {"type": "obs", "what": 'mute', "name": ""}, 'MIC\n{value}',
      {"live": {"type": "obs", "what": 'mute', "name": "", "interval": 1}}),
    P("OBS", 'Virtual camera', "", G, {"type": "obs", "what": 'vcam', "name": ""}, 'CAM\n{value}',
      {"live": {"type": "obs", "what": 'vcam', "name": "", "interval": 1}}),
    P("OBS", 'Save replay', "", G, {"type": "obs", "what": 'replay', "name": ""}, 'REPLAY\n{value}',
      {"live": {"type": "obs", "what": 'replay', "name": "", "interval": 1}}),
    P("Media & System", "Play/Pause", "", G, {"type": "media", "what": "playpause"}),
    P("Media & System", "Next", "", G, {"type": "media", "what": "next"}),
    P("Media & System", "Previous", "", G, {"type": "media", "what": "prev"}),
    P("Media & System", "Vol +", "", G, {"type": "media", "what": "volup"}),
    P("Media & System", "Vol -", "", G, {"type": "media", "what": "voldown"}),
    P("Media & System", "Mute", "", G, {"type": "media", "what": "mute"}),
    P("Media & System", "Mic mute", "", "#7a1f1f", {"type": "media", "what": "micmute"}),
    P("Media & System", "Lock", "", G, {"type": "system", "what": "lock"}),
    P("Media & System", "Sleep", "", G, {"type": "system", "what": "sleep"}),
    P("Media & System", "Brighter", "", G, {"type": "brightness", "mode": "up", "step": 10}),
    P("Media & System", "Dimmer", "", G, {"type": "brightness", "mode": "down", "step": 10}),
    P("Websites", "YouTube", "pack:brand/youtube", "#FF0000", {"type": "website", "url": "https://www.youtube.com"}),
    P("Websites", "Gmail", "pack:brand/gmail", "#EA4335", {"type": "website", "url": "https://mail.google.com"}),
    P("Websites", "GitHub", "pack:brand/github", "#181717", {"type": "website", "url": "https://github.com"}),
    P("Websites", "GazLabs", "emoji:📻", D, {"type": "website", "url": "https://gazlabs.co.uk"}),
    P("Websites", "Google", "pack:brand/google", "#4285F4", {"type": "website", "url": "https://www.google.com"}),
    P("Websites", "Claude", "pack:brand/claude", "#D97757", {"type": "website", "url": "https://claude.ai"}),
]

APP_DIRS = ["/usr/share/applications", "/usr/local/share/applications",
            str(HOME / ".local/share/applications"), "/var/lib/snapd/desktop/applications",
            "/var/lib/flatpak/exports/share/applications",
            str(HOME / ".local/share/flatpak/exports/share/applications")]
ICON_ROOTS = ["/usr/share/icons", str(HOME / ".local/share/icons"),
              "/var/lib/flatpak/exports/share/icons",
              str(HOME / ".local/share/flatpak/exports/share/icons"), "/usr/share/pixmaps"]
_icon_index, _apps, _lib_lock = None, None, threading.Lock()


def build_icon_index():
    idx = {}
    for root in ICON_ROOTS:
        for dp, _dn, fn in os.walk(root):
            if os.path.basename(dp) != "apps" and root != "/usr/share/pixmaps":
                continue
            m = re.search(r"/(\d+)x\d+", dp)
            for f in fn:
                stem, ext = os.path.splitext(f)
                ext = ext.lower()
                if ext == ".png":
                    sc = min(int(m.group(1)), 256) if m else 64
                elif ext == ".svg":
                    sc = 200
                elif ext == ".xpm":
                    sc = 1
                else:
                    continue
                if stem not in idx or sc > idx[stem][0]:
                    idx[stem] = (sc, os.path.join(dp, f))
    return idx


def find_icon(name):
    if not name:
        return ""
    if name.startswith("/"):
        return name if os.path.exists(name) else ""
    hit = _icon_index.get(name)
    return hit[1] if hit else ""


def get_apps():
    global _apps, _icon_index
    with _lib_lock:
        if _apps is not None:
            return _apps
        _icon_index = build_icon_index()
        found = {}
        for d in APP_DIRS:
            if not os.path.isdir(d):
                continue
            for f in sorted(os.listdir(d)):
                if not f.endswith(".desktop"):
                    continue
                cp = configparser.RawConfigParser(strict=False, interpolation=None)
                cp.optionxform = str
                try:
                    cp.read(os.path.join(d, f), encoding="utf-8")
                    e = cp["Desktop Entry"]
                except Exception:
                    continue
                if e.get("Type") != "Application" or e.get("NoDisplay", "").lower() == "true" \
                        or e.get("Hidden", "").lower() == "true":
                    continue
                name, ex = e.get("Name", "").strip(), e.get("Exec", "").strip()
                if not name or not ex:
                    continue
                ex = re.sub(r"%[a-zA-Z]", "", ex).replace("%%", "%").strip()
                if e.get("Terminal", "").lower() == "true":
                    ex = "x-terminal-emulator -e " + ex
                ip = find_icon(e.get("Icon", "").strip())
                found.setdefault(name.lower(), P("Apps", name, ("file:" + ip) if ip else "",
                                                 G, {"type": "command", "cmd": ex}))
        _apps = sorted(found.values(), key=lambda a: a["name"].lower())
        return _apps

# ================================================================ icon packs

POPULAR_MDI = """home folder-open rocket-launch web keyboard console application-cog cog monitor camera video music headphones
gamepad-variant server-network chip memory file-document magnify email phone calendar clock-outline cloud download upload
record stop play pause power restart lock lightbulb radio-tower antenna broadcast wifi volume-high volume-off microphone
skip-next skip-previous play-pause brightness-6 content-copy content-paste undo redo fullscreen image-multiple
note-text folder-download cast bluetooth usb battery thermometer fan swap-horizontal sync star heart bell shield-check""".split()
POPULAR_BRANDS = """youtube github obsstudio claude gmail google discord steam spotify twitch telegram whatsapp x reddit
facebook instagram netflix apple ubuntu linux docker python firefox googlechrome kodi plex jellyfin tailscale
homeassistant raspberrypi arduino wikipedia paypal ebay protonmail signal nextcloud googlemaps googledrive
googlemeet zoom gnome kde linuxmint anthropic""".split()
_pack_idx = {}


def pack_index(kind):
    if kind not in _pack_idx:
        items = []
        if kind == "mdi":
            d = PACKS / "mdi"
            if d.is_dir():
                items = [{"id": "pack:mdi/" + f[:-4], "name": f[:-4].replace("-", " "), "bg": ""}
                         for f in sorted(os.listdir(d)) if f.endswith(".svg")]
        else:
            try:
                for b in json.loads((PACKS / "brands.json").read_text()):
                    if (PACKS / "brands" / (b["slug"] + ".svg")).exists():
                        items.append({"id": "pack:brand/" + b["slug"], "name": b["title"],
                                      "bg": "#" + b["hex"], "slug": b["slug"]})
            except Exception:
                pass
        _pack_idx[kind] = items
    return _pack_idx[kind]


def search_packs(kind, q):
    items = pack_index(kind)
    q = q.strip().lower()
    if not q:
        pop = POPULAR_MDI if kind == "mdi" else POPULAR_BRANDS
        key = (lambda i: i["id"].split("/")[1]) if kind == "mdi" else (lambda i: i["slug"])
        by = {key(i): i for i in items}
        return [by[n] for n in pop if n in by]
    hits = [i for i in items if q in i["name"].lower()]
    hits.sort(key=lambda i: (not i["name"].lower().startswith(q), len(i["name"])))
    return hits[:150]

# ================================================================ input (uinput)

_ui, _ui_lock = None, threading.Lock()
ALIASES = {"ctrl": "leftctrl", "control": "leftctrl", "alt": "leftalt", "shift": "leftshift",
           "super": "leftmeta", "win": "leftmeta", "meta": "leftmeta", "cmd": "leftmeta",
           "return": "enter", "escape": "esc", "del": "delete", "pgup": "pageup",
           "pgdn": "pagedown", "ins": "insert", "dot": "dot", "period": "dot", "print": "sysrq",
           "plus": "kpplus", "caps": "capslock"}
MEDIA_KEYS = {"playpause": "KEY_PLAYPAUSE", "next": "KEY_NEXTSONG", "prev": "KEY_PREVIOUSSONG",
              "volup": "KEY_VOLUMEUP", "voldown": "KEY_VOLUMEDOWN", "mute": "KEY_MUTE",
              "micmute": "KEY_MICMUTE"}


def get_ui():
    global _ui
    with _ui_lock:
        if _ui is None:
            from evdev import UInput, ecodes
            _ui = UInput({ecodes.EV_KEY: list(range(1, 256))}, name="GazDeck virtual keyboard")
            time.sleep(0.4)
        return _ui


def parse_keys(spec):
    from evdev import ecodes
    codes = []
    for part in [p.strip().lower() for p in spec.split("+") if p.strip()]:
        code = getattr(ecodes, "KEY_" + ALIASES.get(part, part).upper(), None)
        if code is None:
            raise ValueError("Unknown key: " + part)
        codes.append(code)
    if not codes:
        raise ValueError("No keys")
    return codes


def press_codes(codes):
    ui = get_ui()
    from evdev import ecodes
    for c in codes:
        ui.write(ecodes.EV_KEY, c, 1)
        ui.syn()
        time.sleep(0.02)
    time.sleep(0.04)
    for c in reversed(codes):
        ui.write(ecodes.EV_KEY, c, 0)
        ui.syn()
        time.sleep(0.02)


_env = None


def gui_env():
    """Make sure launched apps can see the desktop session."""
    global _env
    if _env is None:
        env = os.environ.copy()
        if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
            try:
                out = subprocess.run(["systemctl", "--user", "show-environment"],
                                     capture_output=True, text=True, timeout=5).stdout
                for line in out.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        env.setdefault(k, v)
            except Exception:
                pass
        _env = env
    return _env


def sh(cmd):
    subprocess.Popen(cmd, shell=isinstance(cmd, str), start_new_session=True, cwd=str(HOME),
                     env=gui_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def set_clipboard(text):
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(cmd[0]):
            try:
                p = subprocess.Popen(cmd, stdin=subprocess.PIPE, env=gui_env(),
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
                p.stdin.write(text.encode())
                p.stdin.close()
                time.sleep(0.2)
                if p.poll() in (None, 0):
                    return True
            except Exception:
                pass
    return False

# ================================================================ actions

def set_brightness(v):
    cfg["brightness"] = max(0, min(100, int(v)))
    try:
        if DECK is not None:
            DECK.set_brightness(brightness_now())
    except Exception:
        pass
    try:
        write_cfg()
    except Exception:
        pass


def switch_profile(name):
    with lock:
        if name in cfg["profiles"]:
            view.update(profile=name, nav=["main"])
            cfg["current"] = name
            auto["active"] = False
            try:
                write_cfg()
            except Exception:
                pass
            dirty.set()


auto = {"active": False, "last": None, "recent": [], "extension": False}
power = {"mode": "on", "press": time.time()}
swallowed = set()


def auto_switch(app, title):
    """Called with the focused window. Acts only when the focus changes."""
    if "gazdeck" in title.lower() or (app, title) == auto["last"]:
        return
    auto["last"] = (app, title)
    if app:
        auto["recent"] = [app] + [a for a in auto["recent"] if a != app][:7]
    with lock:
        want_name = desk.match_profile(cfg["profiles"], app, title)
        if want_name:
            auto["active"] = True
        elif auto["active"]:
            auto["active"] = False
            want_name = cfg["auto"].get("default")
        if want_name in cfg["profiles"] and view["profile"] != want_name:
            view.update(profile=want_name, nav=["main"])
            dirty.set()


def power_mode(is_locked, idle):
    d = cfg["dim"]
    if d.get("lock") and is_locked:
        return "lock"
    minutes = num(d.get("idle_min"), 0)
    if minutes > 0 and min(idle, time.time() - power["press"]) >= minutes * 60:
        return "dim"
    return "on"


def brightness_now():
    if power["mode"] == "lock":
        return 0
    if power["mode"] == "dim":
        return max(0, min(cfg["brightness"], int(num(cfg["dim"].get("idle_level"), 10))))
    return cfg["brightness"]


def desk_loop():
    while True:
        try:
            mode = power_mode(desk.locked(), desk.idle_seconds())
            if mode != power["mode"]:
                power["mode"] = mode
                dirty.set()
            f = desk.focus()
            auto["extension"] = f is not None
            if f and mode != "lock":
                auto_switch(*f)
        except Exception as e:
            print("desk loop:", e, flush=True)
        time.sleep(1)


def obs_refresh():
    for key, res in list(live_cache.items()):
        if '"type": "obs"' in key:
            res["ts"] = 0


def do_http(a):
    method = (a.get("method") or "GET").upper()
    body = (a.get("body") or "").encode() or None
    headers = json.loads(a["headers"]) if str(a.get("headers", "")).strip() else {}
    req = urllib.request.Request(a.get("url", ""), data=body, method=method, headers=headers)
    urllib.request.urlopen(req, timeout=10).read(2000)


def do_ssh(a):
    host, cmd = str(a.get("host", "")).strip(), str(a.get("cmd", ""))
    if not host or host.startswith("-") or not cmd:
        raise ValueError("SSH needs a host and a command")
    subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, cmd],
                   timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def do_ha(a):
    domain, _, service = str(a.get("service", "")).partition(".")
    if not (domain and service):
        raise ValueError("Service must look like light.toggle")
    data = json.loads(a["data"]) if str(a.get("data", "")).strip() else {}
    if a.get("entity"):
        data["entity_id"] = a["entity"]
    req = urllib.request.Request(
        "%s/api/services/%s/%s" % (str(a.get("url", "")).rstrip("/"), domain, service),
        data=json.dumps(data).encode(), method="POST",
        headers={"Authorization": "Bearer " + str(a.get("token", "")), "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10).read(2000)


def do_mqtt(a):
    import paho.mqtt.publish as publish
    publish.single(a.get("topic", ""), a.get("payload", ""), hostname=a.get("host", ""),
                   port=int(a.get("port") or 1883))


def do_wol(a):
    mac = re.sub(r"[^0-9a-fA-F]", "", str(a.get("mac", "")))
    if len(mac) != 12:
        raise ValueError("Bad MAC address")
    pkt = b"\xff" * 6 + bytes.fromhex(mac) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(pkt, ("255.255.255.255", 9))


def run_action(a, depth=0):
    if not isinstance(a, dict) or depth > 4:
        return
    t = a.get("type")
    try:
        if t == "command" and a.get("cmd", "").strip():
            sh(a["cmd"])
        elif t == "website" and a.get("url", "").strip():
            u = a["url"].strip()
            sh(["xdg-open", u if "://" in u else "https://" + u])
        elif t == "hotkey":
            press_codes(parse_keys(a.get("keys", "")))
        elif t == "text":
            if a.get("text") and set_clipboard(a["text"]):
                time.sleep(0.1)
                press_codes(parse_keys(a.get("mode") or "ctrl+v"))
                if a.get("enter"):
                    time.sleep(0.15)
                    press_codes(parse_keys("enter"))
        elif t == "media":
            from evdev import ecodes
            press_codes([getattr(ecodes, MEDIA_KEYS[a.get("what")])])
        elif t == "system":
            sh("loginctl lock-session" if a.get("what") == "lock" else "systemctl suspend")
        elif t == "brightness":
            step = int(a.get("step", 10)) * (1 if a.get("mode") == "up" else -1)
            set_brightness(cfg["brightness"] + step)
        elif t == "folder":
            with lock:
                if a.get("page") in cur_profile()["pages"]:
                    view["nav"].append(a["page"])
                    dirty.set()
        elif t == "profile":
            switch_profile(a.get("name"))
        elif t == "delay":
            time.sleep(max(0, min(int(a.get("ms", 0)), 60000)) / 1000)
        elif t == "http":
            do_http(a)
        elif t == "ssh":
            do_ssh(a)
        elif t == "ha":
            do_ha(a)
        elif t == "mqtt":
            do_mqtt(a)
        elif t == "wol":
            do_wol(a)
        elif t == "obs":
            obs.do_action(cfg["obs"], a.get("what"), a.get("name", ""))
            obs_refresh()
        elif t == "multi":
            for sub in a.get("actions", []):
                run_action(sub, depth + 1)
    except Exception as e:
        print("Action error (%s): %s" % (t, e), flush=True)

# ================================================================ key presses (tap / hold / double-tap)

pressed = set()
hold_timers, hold_fired, tap_timers = {}, set(), {}


def flash(i):
    pressed.add(i)
    dirty.set()

    def clear():
        pressed.discard(i)
        dirty.set()
    threading.Timer(0.15, clear).start()


def key_at(i):
    with lock:
        if len(view["nav"]) > 1 and i == 0:
            return "back", None
        k = cur_page()["keys"].get(str(i))
        return "key", (k if isinstance(k, dict) else None)


def run_tap(i):
    with lock:
        nav = list(view["nav"])
        if len(nav) > 1 and i == 0:
            view["nav"].pop()
            dirty.set()
            return
        k = cur_page()["keys"].get(str(i))
        if not isinstance(k, dict):
            return
        states = k.get("states") or [{}]
        toggle = bool(k.get("toggle")) and len(states) > 1
        sync = k.get("sync") if isinstance(k.get("sync"), dict) and k["sync"].get("cmd") else None
        idx = state_index(k, i) if toggle else 0
        action = copy.deepcopy(states[idx].get("action") or {})
        if toggle and not sync:
            tstate[(view["profile"], nav[-1], i)] = (idx + 1) % len(states)
            dirty.set()
    run_action(action)
    if toggle and sync:
        time.sleep(0.8)
        force_refresh(sync_spec(sync))


def run_extra(i, which):
    with lock:
        k = cur_page()["keys"].get(str(i))
        ex = k.get(which) if isinstance(k, dict) else None
        action = copy.deepcopy((ex or {}).get("action") or {})
    run_action(action)


def fire_hold(i):
    hold_timers.pop(i, None)
    hold_fired.add(i)
    flash(i)
    run_extra(i, "hold")


def has_action(ex):
    return isinstance(ex, dict) and isinstance(ex.get("action"), dict) and ex["action"].get("type", "none") != "none"


def on_key(deck, i, down):
    if deck is not None:
        if down:
            was = power["mode"]
            power["press"] = time.time()
            if was != "on":
                swallowed.add(i)          # first press only wakes the deck
                if was == "dim":
                    power["mode"] = "on"
                    dirty.set()
                return
        elif i in swallowed:
            swallowed.discard(i)
            return
    kind, k = key_at(i)
    if kind == "back":
        if down:
            flash(i)
            run_tap(i)
        return
    if k is None:
        return
    hold = k.get("hold") if has_action(k.get("hold")) else None
    dbl = k.get("double") if has_action(k.get("double")) else None
    if down:
        flash(i)
        if not hold and not dbl:
            threading.Thread(target=run_tap, args=(i,), daemon=True).start()
        elif hold:
            t = threading.Timer(max(0.2, num(hold.get("ms"), 600) / 1000), fire_hold, (i,))
            hold_timers[i] = t
            t.start()
        return
    if not hold and not dbl:
        return
    t = hold_timers.pop(i, None)
    if t:
        t.cancel()
    if i in hold_fired:
        hold_fired.discard(i)
        return
    if dbl:
        pt = tap_timers.pop(i, None)
        if pt:
            pt.cancel()
            threading.Thread(target=run_extra, args=(i, "double"), daemon=True).start()
            return

        def single():
            tap_timers.pop(i, None)
            run_tap(i)
        t = threading.Timer(DOUBLE_TAP_S, single)
        tap_timers[i] = t
        t.start()
    else:
        threading.Thread(target=run_tap, args=(i,), daemon=True).start()

# ================================================================ deck drawing

def render_key(i, size):
    if power["mode"] == "lock":
        return render_state({}, size)
    with lock:
        nav = view["nav"]
        if len(nav) > 1 and i == 0:
            return render_back(size)
        k = cur_page()["keys"].get(str(i))
        if not isinstance(k, dict) or not k.get("states"):
            return render_state({}, size)
        st = k["states"][state_index(k, i)]
        return render_state(st, size, live=live_for(st), pressed=i in pressed)


_sent = {}


def redraw(deck, force=False):
    from StreamDeck.ImageHelpers import PILHelper
    size = deck.key_image_format()["size"][0]
    if force:
        _sent.clear()
    if _sent.get("bright") != brightness_now():
        deck.set_brightness(brightness_now())
        _sent["bright"] = brightness_now()
    for i in range(deck.key_count()):
        img = render_key(i, size)
        h = hashlib.md5(img.tobytes()).hexdigest()
        if _sent.get(i) != h:
            deck.set_key_image(i, PILHelper.to_native_key_format(deck, img))
            _sent[i] = h

# ================================================================ extras: favicon, import/export, backups

def fetch_favicon(url):
    host = urlparse(url if "://" in url else "https://" + url).hostname or ""
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("Bad address")
    for src in ("https://www.google.com/s2/favicons?domain=%s&sz=128" % host,
                "https://icons.duckduckgo.com/ip3/%s.ico" % host):
        try:
            req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
            data = urllib.request.urlopen(req, timeout=6).read(2_000_000)
            im = Image.open(io.BytesIO(data)).convert("RGBA")
            if im.width < 32:
                continue
            im.thumbnail((256, 256), Image.LANCZOS)
            ICON_DIR.mkdir(parents=True, exist_ok=True)
            p = ICON_DIR / (uuid.uuid4().hex + ".png")
            im.save(p, "PNG")
            return "file:" + str(p)
        except Exception:
            continue
    raise ValueError("No site icon found")


def collect_icons(obj, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "icon" and isinstance(v, str) and v.startswith("file:"):
                out.add(v)
            else:
                collect_icons(v, out)
    elif isinstance(obj, list):
        for v in obj:
            collect_icons(v, out)


def export_profile(name):
    prof = cfg["profiles"][name]
    icons = set()
    collect_icons(prof, icons)
    assets = {}
    for ic in icons:
        im = _load_icon(ic)
        if im is not None:
            assets[ic[5:]] = base64.b64encode(png_bytes(im)).decode()
    return {"gazdeck": 4, "name": name, "profile": prof, "assets": assets}


def import_profile(d):
    name = str(d.get("name") or "Imported")[:40]
    text = json.dumps(d["profile"])
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    for old, b64 in d.get("assets", {}).items():
        im = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGBA")
        newp = ICON_DIR / (uuid.uuid4().hex + ".png")
        im.save(newp, "PNG")
        text = text.replace("file:" + old, "file:" + str(newp))
    prof = json.loads(text)
    with lock:
        base, n = name, 2
        while name in cfg["profiles"]:
            name = "%s %d" % (base, n)
            n += 1
        new = copy.deepcopy(cfg)
        new["profiles"][name] = prof
        save_cfg(new)
    return name


def list_backups():
    if not BACKUP_DIR.is_dir():
        return []
    out = []
    for f in sorted(BACKUP_DIR.glob("config-*.json"), reverse=True):
        out.append({"name": f.name, "time": time.strftime("%d %b %H:%M", time.localtime(f.stat().st_mtime))})
    return out


def restore_backup(name):
    if not re.fullmatch(r"config-\d{8}-\d{6}\.json", name):
        raise ValueError("Bad backup name")
    data = json.loads((BACKUP_DIR / name).read_text())
    save_cfg(data)


def lan_ips():
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=2).stdout.split()
        return [i for i in out if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", i)]
    except Exception:
        return []

# ================================================================ phone remote (optional, token protected)

REMOTE_PAGE = r"""<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,user-scalable=no">
<title>GazDeck remote</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:#000;color:#ccc;font-family:system-ui,sans-serif;touch-action:manipulation;user-select:none}
#bar{padding:8px 12px;font-size:14px;display:flex;justify-content:space-between}
#g{display:grid;gap:6px;padding:6px}
#g img{width:100%;aspect-ratio:1;border-radius:10px;display:block}
</style>
<div id=bar><span id=path></span><span id=st></span></div><div id=g></div>
<script>
const base=location.pathname.replace(/\/$/,'');
let imgs=[],hashes=[],rc=[0,0];
function build(rows,cols){
  const g=document.getElementById('g'); g.innerHTML=''; imgs=[]; hashes=[];
  g.style.gridTemplateColumns='repeat('+cols+',1fr)';
  for(let i=0;i<rows*cols;i++){
    const im=document.createElement('img'); im.draggable=false;
    const send=d=>fetch(base+'/press/'+i+'/'+d,{method:'POST'}).catch(()=>{});
    im.onpointerdown=e=>{e.preventDefault();send('down')};
    im.onpointerup=()=>send('up'); im.onpointercancel=()=>send('up');
    im.oncontextmenu=e=>e.preventDefault();
    g.appendChild(im); imgs.push(im);
  }
}
async function poll(){
  try{
    const s=await (await fetch(base+'/state')).json();
    if(s.rows!==rc[0]||s.cols!==rc[1]){rc=[s.rows,s.cols];build(s.rows,s.cols)}
    document.getElementById('path').textContent=s.profile+' › '+s.path.join(' › ');
    document.getElementById('st').textContent=s.connected?'deck connected':'no deck';
    s.hashes.forEach((h,i)=>{ if(hashes[i]!==h){hashes[i]=h; imgs[i].src=base+'/key/'+i+'.png?h='+h} });
  }catch(e){document.getElementById('st').textContent='offline'}
}
poll(); setInterval(poll,800);
</script>"""

_remote = {"srv": None}


class RemoteHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype, code=200):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _route(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        tok = cfg.get("remote", {}).get("token", "")
        if len(parts) < 2 or parts[0] != "r" or not tok or not hmac.compare_digest(parts[1], tok):
            return None
        return parts[2:]

    def do_GET(self):
        try:
            rest = self._route()
            if rest is None:
                return self._send("Not found", "text/plain", 404)
            if rest == []:
                self._send(REMOTE_PAGE, "text/html; charset=utf-8")
            elif rest == ["state"]:
                n = deck_info["rows"] * deck_info["cols"]
                with lock:
                    path = [cur_profile()["pages"][p]["name"] for p in view["nav"] if p in cur_profile()["pages"]]
                    prof = view["profile"]
                hashes = [hashlib.md5(render_key(i, 72).tobytes()).hexdigest()[:10] for i in range(n)]
                self._send(json.dumps({"rows": deck_info["rows"], "cols": deck_info["cols"], "profile": prof,
                                       "path": path, "connected": deck_info["connected"], "hashes": hashes}),
                           "application/json")
            elif len(rest) == 2 and rest[0] == "key":
                i = int(rest[1].split(".")[0])
                self._send(png_bytes(render_key(i, 144)), "image/png")
            else:
                self._send("Not found", "text/plain", 404)
        except Exception as e:
            self._send(str(e), "text/plain", 500)

    def do_POST(self):
        try:
            rest = self._route()
            if rest and len(rest) == 3 and rest[0] == "press" and rest[2] in ("down", "up"):
                i = int(rest[1])
                if 0 <= i < deck_info["rows"] * deck_info["cols"]:
                    on_key(None, i, rest[2] == "down")
                return self._send("{}", "application/json")
            self._send("Not found", "text/plain", 404)
        except Exception as e:
            self._send(str(e), "text/plain", 500)


def apply_remote():
    r = cfg.get("remote", {})
    try:
        if r.get("enabled") and _remote["srv"] is None:
            srv = ThreadingHTTPServer(("0.0.0.0", REMOTE_PORT), RemoteHandler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            _remote["srv"] = srv
        elif not r.get("enabled") and _remote["srv"] is not None:
            _remote["srv"].shutdown()
            _remote["srv"].server_close()
            _remote["srv"] = None
    except OSError as e:
        print("Phone remote could not start:", e, flush=True)

# ================================================================ web server (editor, localhost only)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype="application/json", code=200, extra=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _err(self, msg, code=400):
        self._send(json.dumps({"error": str(msg)}), code=code)

    def _host_ok(self):
        return self.client_address[0] == "127.0.0.1" and \
            self.headers.get("Host", "") in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)

    def do_GET(self):
        try:
            if not self._host_ok():
                return self._send("Forbidden", "text/plain", 403)
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/api/config":
                self._send(json.dumps(cfg))
            elif u.path == "/api/info":
                self._send(json.dumps({**deck_info, "view": view, "hostname": socket.gethostname(),
                                       "ips": lan_ips(), "remotePort": REMOTE_PORT,
                                       "version": VERSION, "recent": auto["recent"],
                                       "extension": auto["extension"]}))
            elif u.path == "/api/library":
                lib = [dict(p, preview=p["icon"] or default_icon(p["action"]))
                       for p in PRESETS + get_apps()]
                self._send(json.dumps({"items": lib, "packs": bool(pack_index("mdi"))}))
            elif u.path == "/api/packs":
                self._send(json.dumps(search_packs(q.get("kind", "mdi"), q.get("q", ""))))
            elif u.path == "/api/backups":
                self._send(json.dumps(list_backups()))
            elif u.path == "/api/preview.png":
                if q.get("back"):
                    img = render_back(144)
                else:
                    try:
                        st = json.loads(q.get("s", "{}"))
                    except ValueError:
                        st = {}
                    img = render_state(st, 144, live=live_for(st))
                self._send(png_bytes(img), "image/png")
            elif u.path == "/api/icon":
                ic = load_icon(q.get("i", ""), q.get("tint") or "#ffffff")
                if ic is None:
                    return self._send("", "text/plain", 404)
                ic.thumbnail((64, 64), Image.LANCZOS)
                self._send(png_bytes(ic), "image/png")
            elif u.path == "/api/export":
                name = q.get("profile", "")
                if name not in cfg["profiles"]:
                    return self._err("No such profile", 404)
                safe = re.sub(r"[^A-Za-z0-9_-]+", "_", name)
                self._send(json.dumps(export_profile(name)), "application/json",
                           extra={"Content-Disposition": 'attachment; filename="gazdeck-%s.json"' % safe})
            else:
                self._send((HERE / "ui.html").read_text(encoding="utf-8"), "text/html; charset=utf-8")
        except Exception as e:
            self._err(e, 500)

    def do_POST(self):
        try:
            if not self._host_ok() or self.headers.get("X-GazDeck") != "1":
                return self._send("Forbidden", "text/plain", 403)
            n = int(self.headers.get("Content-Length", 0))
            if n > 30_000_000:
                return self._err("Too big", 413)
            body = self.rfile.read(n)
            if self.path == "/api/config":
                save_cfg(json.loads(body))
                self._send("{}")
            elif self.path == "/api/view":
                v = json.loads(body)
                with lock:
                    p = cfg["profiles"].get(v.get("profile"))
                    nav = v.get("nav")
                    if p and isinstance(nav, list) and nav and nav[0] == "main" \
                            and all(x in p["pages"] for x in nav):
                        view.update(profile=v["profile"], nav=nav)
                        cfg["current"] = v["profile"]
                        dirty.set()
                self._send("{}")
            elif self.path == "/api/upload":
                try:
                    im = Image.open(io.BytesIO(body)).convert("RGBA")
                except Exception:
                    return self._err("Not an image")
                im.thumbnail((512, 512), Image.LANCZOS)
                ICON_DIR.mkdir(parents=True, exist_ok=True)
                p = ICON_DIR / (uuid.uuid4().hex + ".png")
                im.save(p, "PNG")
                self._send(json.dumps({"icon": "file:" + str(p)}))
            elif self.path == "/api/favicon":
                self._send(json.dumps({"icon": fetch_favicon(json.loads(body).get("url", ""))}))
            elif self.path == "/api/import":
                self._send(json.dumps({"name": import_profile(json.loads(body))}))
            elif self.path == "/api/restore":
                restore_backup(json.loads(body).get("name", ""))
                self._send("{}")
            else:
                self._send("Not found", "text/plain", 404)
        except ValueError as e:
            self._err(e)
        except Exception as e:
            self._err(e, 500)


def serve():
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()

# ================================================================ main

def main():
    global DECK
    from StreamDeck.DeviceManager import DeviceManager
    threading.Thread(target=serve, daemon=True).start()
    threading.Thread(target=get_apps, daemon=True).start()
    threading.Thread(target=live_loop, daemon=True).start()
    threading.Thread(target=desk_loop, daemon=True).start()
    apply_remote()

    def warm():
        try:
            get_ui()
        except Exception as e:
            print("Keyboard output unavailable (hotkeys/media/text won't work):", e, flush=True)
    threading.Thread(target=warm, daemon=True).start()

    deck, last_scan = None, 0.0
    while True:
        try:
            if deck is None and time.time() - last_scan > 3:
                last_scan = time.time()
                decks = DeviceManager().enumerate()
                if decks:
                    deck = decks[0]
                    deck.open()
                    deck.reset()
                    DECK = deck
                    rows, cols = deck.key_layout()
                    deck_info.update(connected=True, rows=rows, cols=cols)
                    deck.set_key_callback(on_key)
                    redraw(deck, force=True)
            if dirty.wait(0.5):
                dirty.clear()
                if deck is not None:
                    redraw(deck)
            if deck is not None and not deck.is_open():
                raise RuntimeError("deck closed")
        except Exception as e:
            if deck is not None:
                print("Deck error:", e, flush=True)
                try:
                    deck.close()
                except Exception:
                    pass
            deck, DECK = None, None
            deck_info["connected"] = False
            time.sleep(2)


if __name__ == "__main__":
    main()
