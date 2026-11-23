"""Map Linux evdev keys to the existing Windows scan code and virtual key fields."""
from evdev import ecodes as e

# The original PC keyboard's Linux key codes follow the Set 1 scan codes.
# The wire carries both fields because Windows also needs the virtual key.
_UNEXTENDED = {
    1: 0x1B, 12: 0xBD, 13: 0xBB, 14: 0x08, 15: 0x09,
    26: 0xDB, 27: 0xDD, 28: 0x0D, 29: 0xA2, 39: 0xBA,
    40: 0xDE, 41: 0xC0, 42: 0xA0, 43: 0xDC, 51: 0xBC,
    52: 0xBE, 53: 0xBF, 54: 0xA1, 55: 0x6A, 56: 0xA4,
    57: 0x20, 58: 0x14, 69: 0x90, 70: 0x91, 71: 0x67,
    72: 0x68, 73: 0x69, 74: 0x6D, 75: 0x64, 76: 0x65,
    77: 0x66, 78: 0x6B, 79: 0x61, 80: 0x62, 81: 0x63,
    82: 0x60, 83: 0x6E, 86: 0xE2, 87: 0x7A, 88: 0x7B,
}
for first_scan, keys in ((2, "1234567890"), (16, "QWERTYUIOP"), (30, "ASDFGHJKL"), (44, "ZXCVBNM")):
    _UNEXTENDED.update((scan, ord(key)) for scan, key in enumerate(keys, first_scan))
_UNEXTENDED.update((scan, 0x70 + scan - 59) for scan in range(59, 69))

# Evdev code: (Set 1 scan code without E0 prefix, Windows virtual key).
_EXTENDED = {
    e.KEY_KPENTER: (0x1C, 0x0D), e.KEY_RIGHTCTRL: (0x1D, 0xA3),
    e.KEY_KPSLASH: (0x35, 0x6F), e.KEY_SYSRQ: (0x37, 0x2C),
    e.KEY_RIGHTALT: (0x38, 0xA5), e.KEY_HOME: (0x47, 0x24),
    e.KEY_UP: (0x48, 0x26), e.KEY_PAGEUP: (0x49, 0x21),
    e.KEY_LEFT: (0x4B, 0x25), e.KEY_RIGHT: (0x4D, 0x27),
    e.KEY_END: (0x4F, 0x23), e.KEY_DOWN: (0x50, 0x28),
    e.KEY_PAGEDOWN: (0x51, 0x22), e.KEY_INSERT: (0x52, 0x2D),
    e.KEY_DELETE: (0x53, 0x2E), e.KEY_LEFTMETA: (0x5B, 0x5B),
    e.KEY_RIGHTMETA: (0x5C, 0x5C), e.KEY_COMPOSE: (0x5D, 0x5D),
    e.KEY_MUTE: (0x20, 0xAD), e.KEY_VOLUMEDOWN: (0x2E, 0xAE),
    e.KEY_VOLUMEUP: (0x30, 0xAF), e.KEY_NEXTSONG: (0x19, 0xB0),
    e.KEY_PREVIOUSSONG: (0x10, 0xB1), e.KEY_STOPCD: (0x24, 0xB2),
    e.KEY_PLAYPAUSE: (0x22, 0xB3),
}

LINUX_TO_WINDOWS = {scan: (vk, scan, False) for scan, vk in _UNEXTENDED.items()}
LINUX_TO_WINDOWS.update({key: (vk, scan, True) for key, (scan, vk) in _EXTENDED.items()})
LINUX_TO_WINDOWS[e.KEY_PAUSE] = (0x13, 0, False)
_SCAN_TO_LINUX = {(scan, extended): key for key, (_, scan, extended) in LINUX_TO_WINDOWS.items()
                  if key != e.KEY_PAUSE}
_VK_TO_LINUX = {vk: key for key, (vk, _, extended) in LINUX_TO_WINDOWS.items() if not extended}
_VK_TO_LINUX.update({vk: key for key, (_, vk) in _EXTENDED.items() if key != e.KEY_KPENTER})
_VK_TO_LINUX.update({0x10: e.KEY_LEFTSHIFT, 0x11: e.KEY_LEFTCTRL, 0x12: e.KEY_LEFTALT, 0x0C: e.KEY_KP5})


def linux_key(vk, scan, extended):
    if vk in (0x10, 0xA0, 0xA1) and scan in (0x22A, 0x236):
        return None  # Ignore synthetic Windows Shift transitions around keypad events.
    if vk == 0x13:
        return e.KEY_PAUSE
    # Num Lock can be marked extended by a Windows hook.
    if vk == 0x90:
        return e.KEY_NUMLOCK
    return _SCAN_TO_LINUX.get((scan, extended), _VK_TO_LINUX.get(vk))
