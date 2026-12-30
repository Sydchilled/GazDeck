#!/bin/bash
# Builds gazdeck_5.1_all.deb from ../source. Needs internet, pip, npm and dpkg-deb.
set -e
cd "$(dirname "$(readlink -f "$0")")"
VER=5.1
W=$(mktemp -d); R=$W/root
A=$R/usr/share/gazdeck; E=$R/usr/share/gnome-shell/extensions/gazdeck-focus@gazlabs.co.uk
D=$R/usr/share/doc/gazdeck
mkdir -p "$A/vendor" "$A/packs/mdi" "$A/packs/brands" "$E" "$D" "$R/DEBIAN" "$R/usr/bin" \
  "$R/usr/lib/systemd/user" "$R/usr/lib/udev/rules.d" "$R/usr/lib/modules-load.d" "$R/usr/share/applications"
cp ../source/*.py ../source/ui.html "$A/"
cp extension/* "$E/"
install -m755 gazdeck "$R/usr/bin/gazdeck"
cp ../GazDeck-Handbook.md "$D/"; cp ../CHANGELOG.md "$D/"

# Stream Deck library (MIT)
pip download --quiet --no-deps streamdeck==0.10.0 -d "$W/dl"
python3 -m zipfile -e "$W"/dl/*.whl "$A/vendor"

# Icon packs: Material Design Icons and Simple Icons
(cd "$W/dl" && npm pack --silent @mdi/svg@7.4.47 simple-icons@16.42.0 >/dev/null)
mkdir "$W/mdi" "$W/si"
tar -xzf "$W"/dl/mdi-svg-*.tgz -C "$W/mdi"
tar -xzf "$W"/dl/simple-icons-*.tgz -C "$W/si"
cp "$W"/mdi/package/svg/*.svg "$A/packs/mdi/"
cp "$W"/si/package/icons/*.svg "$A/packs/brands/"
cp "$W"/mdi/package/LICENSE "$A/packs/LICENSE-mdi.txt"
cp "$W"/si/package/LICENSE* "$A/packs/LICENSE-simple-icons.txt"
python3 - "$W/si/package" "$A/packs/brands.json" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
f = next(root.rglob("simple-icons.json"))
data = json.loads(f.read_text())
data = data.get("icons", data) if isinstance(data, dict) else data
have = {p.stem for p in (root / "icons").glob("*.svg")}
out = [{"slug": b["slug"], "title": b["title"], "hex": b["hex"]} for b in data if b.get("slug") in have]
assert len(out) > 1000, "brand list did not match the icons"
Path(sys.argv[2]).write_text(json.dumps(out))
PY

icon() { { echo "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" fill=\"$2\">"
  for y in 6 10.3 14.6; do for x in 1.7 6 10.3 14.6 18.9; do
    echo "<rect x=\"$x\" y=\"$y\" width=\"3.4\" height=\"3.4\" rx=\"0.7\"/>"; done; done
  echo '</svg>'; } > "$1"; }
icon "$A/gazdeck-tray.svg" "#e6e6e6"; icon "$A/gazdeck-tray-off.svg" "#777777"

cat > "$R/usr/lib/systemd/user/gazdeck.service" <<'U'
[Unit]
Description=GazDeck Stream Deck app
After=graphical-session.target

[Service]
ExecStart=/usr/bin/python3 /usr/share/gazdeck/gazdeck.py
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
U
cat > "$R/usr/lib/systemd/user/gazdeck-tray.service" <<'U'
[Unit]
Description=GazDeck tray icon
After=graphical-session.target gazdeck.service

[Service]
ExecStart=/usr/bin/python3 /usr/share/gazdeck/gazdeck-tray.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
U
cat > "$R/usr/lib/udev/rules.d/70-gazdeck.rules" <<'U'
# Only the user logged in at the PC may use the deck and the virtual keyboard
SUBSYSTEM=="usb", ATTRS{idVendor}=="0fd9", TAG+="uaccess"
KERNEL=="hidraw*", SUBSYSTEMS=="usb", ATTRS{idVendor}=="0fd9", TAG+="uaccess"
KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"
U
echo uinput > "$R/usr/lib/modules-load.d/gazdeck.conf"
cat > "$R/usr/share/applications/gazdeck.desktop" <<'U'
[Desktop Entry]
Type=Application
Name=GazDeck
Comment=Stream Deck control
Exec=gazdeck
Icon=/usr/share/gazdeck/gazdeck-tray.svg
Terminal=false
Categories=Utility;
U
SIZE=$(du -sk "$R/usr" | cut -f1)
cat > "$R/DEBIAN/control" <<U
Package: gazdeck
Version: $VER
Architecture: all
Maintainer: SydSoft
Installed-Size: $SIZE
Depends: python3, python3-pil, python3-evdev, python3-websocket, python3-paho-mqtt, python3-gi, gir1.2-gtk-3.0, gir1.2-ayatanaappindicator3-0.1, libhidapi-libusb0, librsvg2-bin, libglib2.0-bin, fonts-dejavu-core, fonts-noto-color-emoji, wl-clipboard, xdg-utils
Recommends: gnome-shell-extension-appindicator, xclip
Section: utils
Priority: optional
Homepage: https://gazlabs.co.uk
Description: GazDeck - control an Elgato Stream Deck on Linux
 Unofficial app, not connected with or endorsed by Elgato.
U
cat > "$R/DEBIAN/postinst" <<'U'
#!/bin/sh
set -e
# v4 script install left rules in /etc that would override the packaged ones
rm -f /etc/udev/rules.d/70-gazdeck.rules /etc/udev/rules.d/71-gazdeck-uinput.rules
modprobe uinput 2>/dev/null || true
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger 2>/dev/null || true
echo "GazDeck installed. Run 'gazdeck' as your normal user, then restart the PC once."
U
chmod -R u=rwX,go=rX "$R"; chmod 755 "$R/DEBIAN/postinst" "$R/usr/bin/gazdeck"
dpkg-deb --root-owner-group --build "$R" ../gazdeck_${VER}_all.deb
rm -rf "$W"
