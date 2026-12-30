# GazDeck (beta)

Control an Elgato Stream Deck on Ubuntu, with a drag-and-drop editor in your browser. A SydSoft app.

![GazDeck editor](screenshot.png)

- Apps, websites, hotkeys, typed text, media keys, folders, multi actions, hold and double-tap
- Live keys: clock, CPU, memory, temperature, ping, website status
- OBS control with live state
- Switches profile to match the app in front
- Dims when idle, blanks when the PC is locked
- Home Assistant, MQTT, SSH, HTTP, Wake on LAN, phone remote

## Beta: please read
This is an early release. Version 5.1 has been tested with a simulated deck and simulated OBS;
the new features have **not yet been confirmed on real hardware**. It is built for the 15-key deck
on Ubuntu with GNOME. Other models and desktops are untested. Please report problems under Issues.

## Install
Download `gazdeck_5.1_all.deb` from Releases, then in a terminal in the download folder:

    sudo apt install ./gazdeck_5.1_all.deb
    gazdeck

Restart the PC once.

## Uninstall

    gazdeck --uninstall

See [the manual](GazDeck-Handbook.md) for everything else.

## Licences
GazDeck is MIT licensed. The package includes python-elgato-streamdeck (MIT),
Material Design Icons and Simple Icons, each with its own licence file.
Brand logos belong to their owners.

GazDeck is unofficial and is not connected with or endorsed by Elgato.
