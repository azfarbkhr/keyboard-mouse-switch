#!/usr/bin/python3
"""Trackpad numpad for the ELAN1200 on the ASUS UX482EG."""

import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys

EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_DROPPED = 0, 3
MT_SLOT, MT_X, MT_Y, MT_ID = 0x2F, 0x35, 0x36, 0x39
EVENT = struct.Struct("@llHHi")
ABS_INFO = struct.Struct("@6i")
UINPUT_SETUP = struct.Struct("@4H80sI")
PAD_NAME = "ELAN1200:00 04F3:3168 Touchpad"
UNIT = "codex-trackpad-numpad.service"
# Linux key codes for 7 8 9 / 4 5 6 / 1 2 3 / 0 . Enter.
GRID = ((8, 9, 10), (5, 6, 7), (2, 3, 4), (11, 52, 28))
MAX_TAP_SECONDS = 0.25
MAX_TRAVEL_MM = 3.5


def ioctl_code(direction, device, number, size=0):
    # _IOC on Linux x86_64 and other asm-generic ioctl architectures.
    return (direction << 30) | (size << 16) | (ord(device) << 8) | number


def axis_info(fd, axis):
    buffer = bytearray(ABS_INFO.size)
    fcntl.ioctl(fd, ioctl_code(2, "E", 0x40 + axis, len(buffer)), buffer)
    return ABS_INFO.unpack(buffer)


def slot_values(fd, axis, count):
    buffer = bytearray(struct.pack("@i", axis) + bytes(4 * count))
    fcntl.ioctl(fd, ioctl_code(2, "E", 0x0A, len(buffer)), buffer)
    return struct.unpack(f"@{count + 1}i", buffer)[1:]


def find_pad():
    for device in sorted(Path("/sys/class/input").glob("event*")):
        if (device / "device/name").read_text().strip() == PAD_NAME:
            return Path("/dev/input") / device.name
    raise RuntimeError(f"Trackpad {PAD_NAME} was not found")


class TapDetector:
    def __init__(self, x_info, y_info):
        self.x_info = x_info
        self.y_info = y_info
        self.reset(occupied=False)

    def reset(self, occupied):
        self.blocked = occupied
        self.contact = None

    def update(self, contacts, timestamp):
        if not contacts:
            tap = self.contact
            valid = not self.blocked
            self.reset(occupied=False)
            if valid and tap and timestamp - tap[3] <= MAX_TAP_SECONDS:
                return self.key_at(tap[1], tap[2])
            return None

        if self.blocked:
            return None

        if len(contacts) != 1:
            self.reset(occupied=True)
            return None

        tracking_id, (x, y) = next(iter(contacts.items()))
        if self.contact is None:
            self.contact = (tracking_id, x, y, timestamp)
            return None

        active_id, start_x, start_y, _ = self.contact
        dx = (x - start_x) / self.x_info[5]
        dy = (y - start_y) / self.y_info[5]
        if active_id != tracking_id or dx * dx + dy * dy > MAX_TRAVEL_MM ** 2:
            self.reset(occupied=True)
        return None

    def key_at(self, x, y):
        _, x_min, x_max, *_ = self.x_info
        _, y_min, y_max, *_ = self.y_info
        col = min(2, max(0, (x - x_min) * 3 // (x_max - x_min + 1)))
        row = min(3, max(0, (y - y_min) * 4 // (y_max - y_min + 1)))
        return GRID[row][col]


class Trackpad:
    def __init__(self, fd):
        self.fd = fd
        self.x_info = axis_info(fd, MT_X)
        self.y_info = axis_info(fd, MT_Y)
        if any(info[1] >= info[2] or info[5] <= 0 for info in (self.x_info, self.y_info)):
            raise RuntimeError("Trackpad reported invalid position ranges or resolution")
        self.detector = TapDetector(self.x_info, self.y_info)
        self.resync()

    def resync(self):
        self.slot, minimum, maximum, *_ = axis_info(self.fd, MT_SLOT)
        count = maximum + 1
        if minimum != 0 or not 0 < count <= 256:
            raise RuntimeError("Trackpad reported an unsupported multitouch slot range")
        ids = slot_values(self.fd, MT_ID, count)
        xs = slot_values(self.fd, MT_X, count)
        ys = slot_values(self.fd, MT_Y, count)
        self.slots = [list(slot) for slot in zip(ids, xs, ys)]
        self.detector.reset(any(tracking_id >= 0 for tracking_id in ids))
        self.dropped = False

    def events(self):
        while data := os.read(self.fd, EVENT.size * 64):
            for seconds, micros, event_type, code, value in EVENT.iter_unpack(data):
                if event_type == EV_SYN and code == SYN_DROPPED:
                    self.dropped = True
                elif event_type == EV_SYN and code == SYN_REPORT:
                    if self.dropped:
                        # A snapshot can include the rest of this batch. Drop the batch.
                        self.resync()
                        break
                    contacts = {item[0]: (item[1], item[2]) for item in self.slots if item[0] >= 0}
                    key = self.detector.update(contacts, seconds + micros / 1_000_000)
                    yield contacts, key
                elif event_type == EV_ABS and not self.dropped:
                    if code == MT_SLOT:
                        self.slot = value
                    elif code in (MT_ID, MT_X, MT_Y):
                        index = {MT_ID: 0, MT_X: 1, MT_Y: 2}[code]
                        self.slots[self.slot][index] = value


@contextmanager
def keyboard():
    fd = os.open("/dev/uinput", os.O_WRONLY)
    try:
        fcntl.ioctl(fd, ioctl_code(1, "U", 100, 4), EV_KEY)
        # Advertise standard keyboard capabilities so udev labels it a keyboard.
        # emit_key only sends keys in GRID.
        for code in range(1, 54):
            fcntl.ioctl(fd, ioctl_code(1, "U", 101, 4), code)
        setup = UINPUT_SETUP.pack(0x06, 0, 0, 1, b"Trackpad Numpad", 0)
        fcntl.ioctl(fd, ioctl_code(1, "U", 3, len(setup)), setup)
        fcntl.ioctl(fd, ioctl_code(0, "U", 1))
        name = bytearray(64)
        fcntl.ioctl(fd, ioctl_code(2, "U", 44, len(name)), name)
        sys_device = Path("/sys/devices/virtual/input") / name.rstrip(b"\0").decode()
        event_device, = sys_device.glob("event*")
        subprocess.run(["udevadm", "wait", "--timeout=5", str(event_device)], check=True)
        yield fd, event_device
    finally:
        os.close(fd)


def emit_key(fd, code):
    for event_type, key, value in ((EV_KEY, code, 1), (EV_SYN, 0, 0),
                                   (EV_KEY, code, 0), (EV_SYN, 0, 0)):
        os.write(fd, EVENT.pack(0, 0, event_type, key, value))


def signal_ready():
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
            connection.sendto(b"READY=1", address)


def open_pad():
    path = find_pad()
    try:
        return open(path, "rb", buffering=0)
    except PermissionError as error:
        raise RuntimeError(f"Read access is required for {path} ({PAD_NAME})") from error


def watch_pad(probe):
    if probe:
        with open_pad() as pad:
            fd = pad.fileno()
            trackpad = Trackpad(fd)
            print(f"{pad.name} X range {trackpad.x_info[1:3]}, Y range {trackpad.y_info[1:3]}",
                  flush=True)
            labels = dict(zip((code for row in GRID for code in row),
                              ("7", "8", "9", "4", "5", "6", "1", "2", "3", "0", ".", "Enter")))
            for contacts, key in trackpad.events():
                if contacts or key is not None:
                    label = labels[key] if key is not None else ""
                    print(f"{contacts} {label}", flush=True)
        return

    # Activate the virtual keyboard before opening and taking over the pad.
    with keyboard() as (output, _), open_pad() as pad:
        fd = pad.fileno()
        fcntl.ioctl(fd, ioctl_code(1, "E", 0x90, 4), 1)
        trackpad = Trackpad(fd)
        signal_ready()
        for _, key in trackpad.events():
            if key is not None:
                emit_key(output, key)


def toggle():
    lock_path = Path(os.environ["XDG_RUNTIME_DIR"]) / "trackpad-numpad.lock"
    with lock_path.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        active = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", UNIT]
        ).returncode == 0
        if active:
            subprocess.run(["systemctl", "--user", "stop", UNIT], check=True)
            status = "Trackpad mode"
        else:
            path = find_pad()
            if not os.access(path, os.R_OK):
                raise RuntimeError(f"Read access is required for {path} ({PAD_NAME})")
            subprocess.run(
                ["systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}",
                 "--service-type=notify", "--property=TimeoutStartSec=8s",
                 sys.executable, str(Path(__file__).resolve()), "run"],
                check=True,
            )
            status = "Numpad mode"
        subprocess.run(["notify-send", "Trackpad Numpad", status], check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("toggle", "run", "probe", "check-keyboard", "device"))
    args = parser.parse_args()
    try:
        if args.action == "device":
            print(find_pad())
        elif args.action == "toggle":
            toggle()
        elif args.action == "check-keyboard":
            with keyboard() as (_, path):
                subprocess.run(["udevadm", "info", "--query=property", str(path)], check=True)
        else:
            watch_pad(probe=args.action == "probe")
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        if args.action == "toggle":
            subprocess.run(["notify-send", "Trackpad Numpad", str(error)], check=False)
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
