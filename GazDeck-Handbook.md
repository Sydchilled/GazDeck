# GazDeck 5.1 beta: manual

GazDeck runs a 15-key Elgato Stream Deck on Ubuntu with GNOME. It is unofficial and not connected with Elgato.

**Contents:** Install · First steps · Keys · Actions · Live keys · Profiles · Dimming · OBS · Phone remote · Backups · Files · Problems · Uninstall · Building · Beta notes

## Install
You need Ubuntu with GNOME (window switching needs GNOME 45 or later).
In a **terminal**, in the folder holding the download:

    sudo apt install ./gazdeck_5.1_all.deb
    gazdeck

Then restart the PC once. After that GazDeck starts when you log in.
Run `gazdeck` as your normal user, not with sudo.

Upgrading from the old v4 script: your keys are kept, the old autostart is removed, and a copy of the
old settings is saved as `~/.config/gazdeck/config-v4-backup.json`.

## First steps
1. Plug in the deck. The tray icon shows whether it is found.
2. Open **GazDeck** from the app menu, or go to http://127.0.0.1:8765 (this PC only).
3. Drag an action from the left onto a key. Changes save by themselves.
4. Press the key.

The editor works without a deck plugged in.

## Keys
- **Edit:** click a key, then use the right-hand panel.
- **Move:** drag one key onto another to swap them.
- **Clear:** **Clear this key**, at the bottom of the panel.
- **Undo / redo:** Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y.
- **Look:** title, position, size, colours, gradient, border, corner radius.
- **Icons:** Material icons, brand logos, emoji, your own image, or a website's icon.
  Fetching a website's icon sends its host name to Google's or DuckDuckGo's icon service.
- **Hold / double-tap:** tick the box in the panel to give a key a second action.
- **Toggle:** two states, each with its own look and action. Optional **Smart sync** command shows the
  real state (exit code 0 means on).

## Actions
| Action | What to fill in |
|---|---|
| Open app / command | A command. Installed apps are also listed under **Apps** |
| Website | Address |
| Hotkey | For example `ctrl+shift+t` |
| Type text | The text. It is pasted, so it replaces what is on the clipboard |
| Multi action | A list run in order; add a **Delay** between steps if needed |
| Folder | A page of more keys. The top-left key inside goes **Back** |
| Switch profile | Profile name |
| Media | Play/pause, next, previous, volume, mute, mic mute |
| System | Lock or sleep the PC |
| Deck brightness | Brighter or dimmer |
| HTTP request | URL, method, optional headers and body |
| SSH command | `user@host` and command. Needs SSH key login |
| Home Assistant | Address, long-lived token, service, entity |
| MQTT publish | Broker, port, topic, payload (no login or TLS) |
| Wake on LAN | MAC address |
| OBS | See below |

## Live keys
Show a clock, date, CPU, memory, temperature, disk, ping, website status, command output or OBS state.
Put `{value}` in the title where the value should appear. Amber and red limits can be set for the
number-based ones.

## Profiles
**New**, **Rename**, **Delete**, **Export** and **Import** are at the top.
Only import profiles from people you trust: a key can run any command.

### Switch profile by app
1. Make a profile, for example OBS.
2. Bring the app to the front once, then open **Auto & dim** and click its name under "Recently used apps".
3. Choose the profile to go back to when no app matches.

Write `title:youtube` to match a window title instead of an app. The editor's own window never triggers
a switch. This uses a small GNOME extension, which lets programs in your login session read the front
window's title.

## Dimming
Under **Auto & dim**: idle minutes (0 = never), dimmed brightness, and blank while locked.
The first press on a dimmed deck only wakes it. While locked, presses on the deck do nothing.

## OBS
1. In OBS: **Tools → WebSocket Server Settings**, tick Enable. **Show Connect Info** gives the password.
2. In GazDeck: **OBS**, enter the password. Use address 127.0.0.1 and port 4455 if OBS is on this PC.
3. Drag keys from the **OBS** group. For scene and mute, type the exact name in the Action box.

A key shows red while that item is active, and "no OBS" if GazDeck cannot connect.
Save replay needs OBS's replay buffer running.

## Phone remote
Off by default. **Phone remote** gives a secret link to press your keys from a phone.
It is plain HTTP: use it on your home network or a VPN such as Tailscale only. Anyone with the link can
press your keys, so make a new link if it gets out.

## Backups
GazDeck keeps up to 50 copies of your layout, at most one every 5 minutes. **Backups** restores one.
To move to another PC, use **Export** and **Import**, or copy `~/.config/gazdeck`.

## Files
| Path | What |
|---|---|
| `~/.config/gazdeck/config.json` | Your settings, including any OBS password and tokens. Do not share it |
| `~/.config/gazdeck/backups/` | Automatic backups |
| `~/.config/gazdeck/icons/` | Your uploaded icons |
| `/usr/share/gazdeck/` | The app |
| `/usr/share/gnome-shell/extensions/gazdeck-focus@gazlabs.co.uk/` | Window helper |

## Problems
In a **terminal**:

    systemctl --user status gazdeck --no-pager
    journalctl --user -u gazdeck -n 20 --no-pager
    systemctl --user restart gazdeck

- **Deck not found:** replug it, then restart the PC if you have just installed.
- **No tray icon:** log out and back in.
- **Profiles do not switch:** run `gnome-extensions info gazdeck-focus@gazlabs.co.uk`; it should be enabled.
- **Hotkeys do nothing:** look for "Keyboard output unavailable" in the journal.
- **Browser "zygote" or "Broken pipe" messages** when running `gazdeck` can be ignored if the editor opens.

## Uninstall

    gazdeck --uninstall

It asks whether to delete your settings (Enter keeps them), then asks for your sudo password.
Restart afterwards.

## Building
`bash packaging/build-deb.sh` makes the `.deb`. It needs internet, pip, npm and dpkg-deb.

## Beta notes
Tested with a simulated deck and simulated OBS. Not yet confirmed on real hardware for 5.x: deck display,
dimming, lock blanking, app switching, OBS and uninstall. Other deck models and desktops are untested.
When reporting a problem, include your Ubuntu version, deck model and the journal lines above.
