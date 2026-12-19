#!/usr/bin/python3
"""Install the two repository-based GNOME shortcuts for this desktop user."""

import shlex
from pathlib import Path

from gi.repository import Gio

MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
CUSTOM_KEYS = MEDIA_KEYS + ".custom-keybinding"
BASE = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
SHORTCUTS = (
    ("trackpad-numpad", "Toggle Trackpad Numpad", "<Super><Shift>n", "trackpad-numpad.py"),
    ("chatgpt-controls", "Toggle ChatGPT controls", "<Super><Shift>h", "chatgpt-controls.py"),
)


def main():
    desktop = Path(__file__).resolve().parent
    settings = Gio.Settings.new(MEDIA_KEYS)
    paths = list(settings.get_strv("custom-keybindings"))
    entries = []

    for key, name, binding, filename in SHORTCUTS:
        path = f"{BASE}{key}/"
        for other_path in paths:
            if other_path == path:
                continue
            other = Gio.Settings.new_with_path(CUSTOM_KEYS, other_path)
            if other.get_string("binding") == binding:
                raise SystemExit(f"{binding} is already assigned to {other.get_string('name')}.")

        entry = Gio.Settings.new_with_path(CUSTOM_KEYS, path)
        command = shlex.join(("/usr/bin/python3", str(desktop / filename), "toggle"))
        entries.append((entry, {"name": name, "binding": binding, "command": command}))
        if path not in paths:
            paths.append(path)

    for entry, values in entries:
        entry.delay()
        for key, value in values.items():
            if not entry.set_string(key, value):
                entry.revert()
                raise SystemExit(f"Could not save the GNOME shortcut for {values['name']}.")
        entry.apply()

    if not settings.set_strv("custom-keybindings", paths):
        raise SystemExit("Could not update the GNOME shortcut list.")
    Gio.Settings.sync()
    for entry, _ in entries:
        print(f"{entry.get_string('binding')}  {entry.get_string('name')}")


if __name__ == "__main__":
    main()
