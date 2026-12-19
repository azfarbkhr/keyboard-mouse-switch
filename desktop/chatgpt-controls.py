#!/usr/bin/python3
"""Desktop controls for ChatGPT, RONIN EMINENCE, and Mi Mouse3C."""

import argparse
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import ctypes as C
import errno
import fcntl
import json
import math
import os
import queue
import selectors
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, Gio, GLib

INPUT = Path("/dev/input")
HEADSET = "RONIN EMINENCE (AVRCP)"
HEADSET_INPUT_ID = ("0005", "05d6", "000a")
HEADSET_OUTPUT = "bluez_output.6B:44:37:3C:03:20"
MOUSE = "Mi Mouse3C Mouse"
EVENT = struct.Struct("@llHHi")
EVIOCGRAB = 0x40044590
EV_SYN, EV_KEY = 0, 1
SYN_DROPPED = 3
MEDIA = {164, 200, 201, 207, 119}
THUMB = {275: "down", 276: "up"}
DICTATE = "Dictate"
SEND = "Transcribe and send"
CANCEL = "Cancel dictation"
UNIT = "keyboard-switcher-chatgpt-controls.service"
MIC_DELAY = 3
MIC_START_TIMEOUT = 6
COMPLETION_QUIET_SECONDS = 5


def pipewire_graph():
    return json.loads(subprocess.check_output(["pw-dump"], timeout=3))


def earbuds_output():
    for device in pipewire_graph():
        props = device.get("info", {}).get("props", {})
        if (props.get("media.class") == "Audio/Sink"
                and props.get("node.name") == HEADSET_OUTPUT):
            return props["node.name"]


def play_pcm(output, rate, pcm):
    stream = f"chatgpt-controls-audio-{os.getpid()}"
    properties = f"{{ node.name = {stream} node.dont-move = true node.dont-reconnect = true }}"
    with subprocess.Popen(
        ["pw-play", "--target", output, "--properties",
         properties, "--raw", "--format", "s16", "--channels", "1", "--rate", str(rate),
         "--volume", "0.65", "-"], stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as player:
        try:
            # WirePlumber can pick another sink if the earbuds disappear. Keep
            # the stream silent until its only destination is the named sink.
            deadline = time.monotonic() + 2
            while player.poll() is None and time.monotonic() < deadline:
                graph = pipewire_graph()
                nodes = {
                    item["id"]: item["info"]["props"].get("node.name")
                    for item in graph if item["type"] == "PipeWire:Interface:Node"
                }
                targets = {
                    nodes.get(item["info"]["input-node-id"])
                    for item in graph if item["type"] == "PipeWire:Interface:Link"
                    and nodes.get(item["info"]["output-node-id"]) == stream
                }
                if targets == {output}:
                    break
                time.sleep(0.06)
            else:
                raise RuntimeError("PipeWire did not link playback to the RONIN earbuds.")
            _, error = player.communicate(pcm, timeout=5 + len(pcm) / (2 * rate))
            if player.returncode:
                raise RuntimeError(error.decode(errors="replace").strip() or "PipeWire playback failed.")
        finally:
            if player.poll() is None:
                player.kill()


def ping(kind):
    rate = 24000
    duration = int(rate * 0.14)
    frequency = 1040 if kind == "start" else 620
    samples = array("h", (
        round(7000 * math.sin(math.tau * frequency * i / rate) *
              min(1, i / 160, (duration - i) / 720))
        for i in range(duration)
    ))
    return rate, samples.tobytes()


class Speech:
    """Synthesize a local PCM stream so PipeWire can target the earbuds."""

    def __init__(self):
        self.lib = C.CDLL("libespeak-ng.so.1")
        callback_type = C.CFUNCTYPE(C.c_int, C.POINTER(C.c_short), C.c_int, C.c_void_p)
        self.callback = callback_type(self.collect)
        self.lib.espeak_Initialize.argtypes = [C.c_int, C.c_int, C.c_char_p, C.c_int]
        self.lib.espeak_SetSynthCallback.argtypes = [callback_type]
        self.lib.espeak_SetSynthCallback.restype = None
        self.lib.espeak_Synth.argtypes = [
            C.c_char_p, C.c_size_t, C.c_uint, C.c_int, C.c_uint, C.c_uint,
            C.c_void_p, C.c_void_p,
        ]
        self.lib.espeak_SetVoiceByName.argtypes = [C.c_char_p]
        # Synchronous callback output, with espeakINITIALIZE_DONT_EXIT.
        self.rate = self.lib.espeak_Initialize(2, 0, None, 0x8000)
        if self.rate <= 0:
            raise RuntimeError("Could not initialize the local text-to-speech engine.")
        self.lib.espeak_SetSynthCallback(self.callback)
        self.lib.espeak_SetVoiceByName(b"en")
        self.samples = bytearray()

    def collect(self, samples, count, _events):
        if samples and count:
            self.samples.extend(C.string_at(samples, count * C.sizeof(C.c_short)))
        return 0

    def synthesize(self, message):
        self.samples.clear()
        text = message.encode("utf-8")
        # Input is UTF-8 plain text.
        if self.lib.espeak_Synth(text, len(text) + 1, 0, 1, 0, 1, None, None) != 0:
            raise RuntimeError("Could not synthesize the completion announcement.")
        return self.rate, bytes(self.samples)


def run_audio(events, stop):
    speech = None
    while not stop.is_set():
        try:
            kind, message = events.get(timeout=0.25)
        except queue.Empty:
            continue
        try:
            output = earbuds_output()
            if not output:
                continue
            if kind == "speech":
                if speech is None:
                    speech = Speech()
                rate, pcm = speech.synthesize(message)
            else:
                rate, pcm = ping(kind)
            if pcm and not stop.is_set():
                play_pcm(output, rate, pcm)
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
            say(f"Earbud audio unavailable: {exc}")


class CompletionBatch:
    def __init__(self, turns):
        self.seen = {turn for _, turn, status, _ in turns if status != "inProgress"}
        self.finished = {}
        self.idle_since = None

    def update(self, turns, queued, now):
        for thread, turn, status, title in turns:
            if status == "inProgress" or turn in self.seen:
                continue
            self.seen.add(turn)
            if status == "completed":
                self.finished[thread] = title
            else:
                self.finished.pop(thread, None)
            self.idle_since = None
        if queued or any(status == "inProgress" for _, _, status, _ in turns):
            self.idle_since = None
        elif self.finished:
            if self.idle_since is None:
                self.idle_since = now
            if now - self.idle_since >= COMPLETION_QUIET_SECONDS:
                names = list(self.finished.values())
                self.finished.clear()
                self.idle_since = None
                if len(names) == 1:
                    return f"Chat complete. {names[0]}."
                return f"All {len(names)} chats complete. " + ". ".join(names) + "."


DESKTOP_CHAT = (
    "t.archived = 0 AND t.originator = 'Codex Desktop' "
    "AND coalesce(t.thread_source, 'user') IN ('user', 'voice_chat')"
)


def codex_activity(db):
    turns = db.execute(
        f"""SELECT h.thread_id, h.turn_id, h.status,
                   coalesce(nullif(t.name, ''), nullif(t.title, ''), 'Untitled chat')
            FROM thread_turns h JOIN state.threads t ON t.id = h.thread_id
            WHERE {DESKTOP_CHAT}
            ORDER BY h.thread_id, h.rollout_ordinal"""
    ).fetchall()
    queued = db.execute(
        f"""SELECT 1 FROM followups.queued_items q JOIN state.threads t ON t.id = q.thread_id
            WHERE {DESKTOP_CHAT} LIMIT 1"""
    ).fetchone()
    return turns, bool(queued)


def watch_completions(audio_events, stop):
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser().resolve()
    batch = None
    warned = False
    while not stop.is_set():
        try:
            history = (home / "thread_history_1.sqlite").as_uri() + "?mode=ro"
            with closing(sqlite3.connect(history, uri=True, timeout=0.3)) as db:
                db.execute("ATTACH ? AS state", ((home / "state_5.sqlite").as_uri() + "?mode=ro",))
                db.execute("ATTACH ? AS followups", ((home / "queue_1.sqlite").as_uri() + "?mode=ro",))
                db.execute("BEGIN")
                turns, queued = codex_activity(db)
            if batch is None:
                batch = CompletionBatch(turns)
            else:
                message = batch.update(turns, queued, time.monotonic())
                if message:
                    say(message)
                    audio_events.put(("speech", message))
            warned = False
        except sqlite3.Error as exc:
            if batch is not None:
                batch.idle_since = None
            if not warned:
                say(f"Completion announcements waiting for local Codex history: {exc}")
                warned = True
        stop.wait(1)


def say(message):
    print(message, flush=True)


class ChatTitleIndicator:
    """Publish a label through Ubuntu's existing GNOME AppIndicator extension."""

    PATH = "/ChatGPTControls"
    ITEM = "org.kde.StatusNotifierItem"
    WATCHER = "org.kde.StatusNotifierWatcher"
    PROPERTIES = {
        "Category": ("s", "ApplicationStatus"),
        "Id": ("s", "chatgpt-controls"),
        "Title": ("s", "ChatGPT"),
        "Status": ("s", "Active"),
        "Menu": ("o", "/NO_DBUSMENU"),
        "IconName": ("s", "chat-symbolic"),
        "XAyatanaLabel": ("s", "ChatGPT"),
    }

    def __init__(self):
        self.properties = {name: GLib.Variant(*value) for name, value in self.PROPERTIES.items()}
        fields = "".join(f'<property name="{name}" type="{kind}" access="read"/>'
                         for name, (kind, _) in self.PROPERTIES.items())
        info = Gio.DBusNodeInfo.new_for_xml(f'<node><interface name="{self.ITEM}">{fields}</interface></node>')
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.registration = self.bus.register_object_with_closures2(
            self.PATH, info.interfaces[0], None, self.get_property, None
        )
        self.bus.call(
            self.WATCHER, "/StatusNotifierWatcher", self.WATCHER, "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (self.PATH,)), None, Gio.DBusCallFlags.NONE,
            5000, None, self.on_registered,
        )

    def get_property(self, connection, sender, path, interface, name):
        return self.properties[name]

    def on_registered(self, connection, result):
        try:
            connection.call_finish(result)
        except GLib.Error as exc:
            say(f"Top-bar title unavailable: {exc.message}")

    def update(self, **values):
        changed = {}
        for name, value in values.items():
            if self.properties[name].unpack() != value:
                changed[name] = self.properties[name] = GLib.Variant("s", value)
        if changed:
            self.bus.emit_signal(
                None, self.PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (self.ITEM, changed, [])),
            )

    def show_title(self, name):
        name = " ".join(name.split()) or "ChatGPT"
        label = name if len(name) <= 44 else name[:43].rstrip() + "…"
        self.update(Title=name, XAyatanaLabel=label)
        return GLib.SOURCE_REMOVE

    def close(self):
        try:
            self.update(Status="Passive")
        finally:
            self.bus.unregister_object(self.registration)


def error_if_negative(result):
    if result < 0:
        raise OSError(-result, os.strerror(-result))
    return result


class MouseRelay:
    """Clone the mouse's capabilities and forward its ordinary input events."""

    def __init__(self, source_fd):
        lib = C.CDLL("libevdev.so.2")
        ptr = C.c_void_p
        signatures = {
            "libevdev_new_from_fd": ([C.c_int, C.POINTER(ptr)], C.c_int),
            "libevdev_set_name": ([ptr, C.c_char_p], None),
            "libevdev_free": ([ptr], None),
            "libevdev_uinput_create_from_device": ([ptr, C.c_int, C.POINTER(ptr)], C.c_int),
            "libevdev_uinput_get_devnode": ([ptr], C.c_char_p),
            "libevdev_uinput_write_event": ([ptr, C.c_uint, C.c_uint, C.c_int], C.c_int),
            "libevdev_uinput_destroy": ([ptr], None),
        }
        for name, (types, result) in signatures.items():
            function = getattr(lib, name)
            function.argtypes, function.restype = types, result
        self.lib = lib
        self.device = ptr()
        source = ptr()
        error_if_negative(lib.libevdev_new_from_fd(source_fd, C.byref(source)))
        try:
            lib.libevdev_set_name(source, b"ChatGPT controls mouse relay")
            # Ask libevdev to open and own /dev/uinput.
            error_if_negative(lib.libevdev_uinput_create_from_device(
                source, -2, C.byref(self.device)
            ))
        finally:
            lib.libevdev_free(source)
        try:
            devnode = lib.libevdev_uinput_get_devnode(self.device)
            if not devnode:
                raise RuntimeError("The virtual mouse did not get an input device.")
            self.path = os.fsdecode(devnode)
            subprocess.run(["udevadm", "wait", "--timeout=5", self.path], check=True)
        except BaseException:
            self.close()
            raise

    def write(self, kind, code, value):
        error_if_negative(self.lib.libevdev_uinput_write_event(self.device, kind, code, value))

    def close(self):
        self.lib.libevdev_uinput_destroy(self.device)


def devices():
    found = {}
    headset_events = []
    for entry in Path("/sys/class/input").glob("event*"):
        device = entry / "device"
        try:
            name = (device / "name").read_text().strip()
            if name.endswith(" (AVRCP)"):
                input_id = tuple((device / "id" / key).read_text().strip()
                                 for key in ("bustype", "vendor", "product"))
                if input_id == HEADSET_INPUT_ID:
                    headset_events.append(INPUT / entry.name)
        except OSError:
            continue
        if name == MOUSE:
            found[name] = INPUT / entry.name
    if len(headset_events) == 1:
        found[HEADSET] = headset_events[0]
    return found


def children(node):
    for index in range(node.get_child_count()):
        child = node.get_child_at_index(index)
        if child is not None:
            yield child


def descendants(node):
    for child in children(node):
        yield child
        if child.get_role_name() not in {"paragraph", "static", "code", "image", "text"}:
            yield from descendants(child)


def has_state(node, state):
    return node.get_state_set().contains(state)


def app_window():
    windows = [
        window for app in children(Atspi.get_desktop(0))
        if app.get_name() in {"ChatGPT", "Codex"}
        for window in children(app) if window.get_role_name() == "frame"
    ]
    if len(windows) == 1:
        return windows[0]
    active = [window for window in windows if has_state(window, Atspi.StateType.ACTIVE)]
    if len(active) == 1:
        return active[0]
    raise RuntimeError("Open one ChatGPT desktop window, or focus the window to control.")


def click(button):
    actions = button.get_action_iface()
    if (actions is None or not Atspi.Action.get_n_actions(actions)
            or not Atspi.Action.do_action(actions, 0)):
        raise RuntimeError(f"ChatGPT did not activate {button.get_name()}.")


class ChatView:
    def __init__(self, wait_for_sidebar=False):
        self.window = app_window()
        if wait_for_sidebar:
            # Chromium can expose its window before it starts the web
            # accessibility tree. Request that tree from this window only.
            self.window.get_attributes()
            self.window.get_relation_set()
        deadline = time.monotonic() + (3 if wait_for_sidebar else 0)
        while True:
            sidebar = next((node for node in descendants(self.window)
                            if node.get_attributes().get("id") == "app-shell-sidebar"), None)
            if sidebar is not None or time.monotonic() >= deadline:
                break
            time.sleep(0.15)
        if sidebar is None:
            raise RuntimeError("Open a chat in the ChatGPT desktop app with the sidebar visible.")
        self.rows = []
        self.current = None
        selected = []
        for node in descendants(sidebar):
            if node.get_role_name() != "panel":
                continue
            attrs = node.get_attributes()
            if "data-[app-action-sidebar-thread-selected=true]" not in attrs.get("class", ""):
                continue
            name = node.get_name()
            button = next((child for child in children(node)
                           if child.get_role_name() == "button" and child.get_name() == name), None)
            if button is None:
                continue
            if attrs.get("current") == "page" or button.get_attributes().get("current") == "page":
                selected.append(len(self.rows))
            self.rows.append(button)
        if len(selected) == 1:
            self.current = selected[0]

    def current_row(self):
        if self.current is None:
            raise RuntimeError("Open a chat that is visible in the sidebar.")
        return self.rows[self.current]

    def composer(self, wait=False):
        title = self.current_row().get_name()
        deadline = time.monotonic() + (1.5 if wait else 0)
        while True:
            controls = self.composer_controls(title)
            if controls or time.monotonic() >= deadline:
                return controls
            time.sleep(0.15)

    def composer_controls(self, title):
        documents = [node for node in descendants(self.window)
                     if node.get_role_name() == "document web" and node.get_name() == title]
        if len(documents) != 1:
            return {}
        conversations = [node for node in descendants(documents[0])
                         if node.get_role_name() == "landmark" and node.get_name() == "Conversation"]
        if len(conversations) != 1:
            return {}
        pane = conversations[0]
        pane_rect = Atspi.Component.get_extents(pane.get_component_iface(), Atspi.CoordType.WINDOW)
        controls = {}
        for node in descendants(pane):
            if node.get_role_name() != "button":
                continue
            name = node.get_name()
            if name in {DICTATE, SEND, CANCEL} and has_state(node, Atspi.StateType.SHOWING):
                rect = Atspi.Component.get_extents(node.get_component_iface(), Atspi.CoordType.WINDOW)
                if (rect.width <= 0 or rect.height <= 0
                        or rect.x >= pane_rect.x + pane_rect.width or rect.x + rect.width <= pane_rect.x
                        or rect.y >= pane_rect.y + pane_rect.height or rect.y + rect.height <= pane_rect.y):
                    continue
                if name in controls:
                    return {}
                controls[name] = node
        return controls


class ChatActions:
    def __init__(self, show_title, audio_events):
        self.show_title = show_title
        self.audio_events = audio_events
        self.recording_row = None
        self.last_tap = 0.0
        self.mic_started_at = None
        self.mic_seen_active = False
        self.mic_start_cued = False
        self.wait_for_mic_idle = False

    def finish_mic(self):
        if self.mic_seen_active:
            self.audio_events.put(("stop", None))
        self.mic_started_at = None
        self.mic_seen_active = False
        self.mic_start_cued = False

    def observe_composer(self, controls, cue_start=True):
        now = time.monotonic()
        active = SEND in controls or CANCEL in controls
        idle = DICTATE in controls and not active
        if idle:
            self.wait_for_mic_idle = False
            if self.mic_seen_active or (
                self.mic_started_at is not None and now - self.mic_started_at >= MIC_START_TIMEOUT
            ):
                self.finish_mic()
                self.recording_row = None
        elif active and not self.wait_for_mic_idle:
            if self.mic_started_at is None:
                self.mic_started_at = now
            self.mic_seen_active = True
            if cue_start and not self.mic_start_cued and now - self.mic_started_at >= MIC_DELAY:
                self.audio_events.put(("start", None))
                self.mic_start_cued = True

    def dictation(self, event_time):
        if event_time - self.last_tap < 0.35:
            return
        self.last_tap = event_time
        view = ChatView()
        row = view.current_row()
        controls = view.composer(wait=True)
        if not controls:
            raise RuntimeError("Could not identify the composer for the selected chat. Try the tap again.")
        self.observe_composer(controls, cue_start=False)
        if self.recording_row is not None:
            if row != self.recording_row:
                raise RuntimeError("Return to the chat where dictation started before sending.")
            if SEND in controls:
                click(controls[SEND])
                self.recording_row = None
                self.finish_mic()
                self.wait_for_mic_idle = True
                say("ChatGPT is transcribing and sending.")
                return
            raise RuntimeError("ChatGPT is still preparing or finishing dictation. Try again in a moment.")

        if DICTATE not in controls:
            raise RuntimeError("The native Dictate button is unavailable in this chat.")
        click(controls[DICTATE])
        self.recording_row = row
        self.mic_started_at = time.monotonic()
        say("Dictation requested. Tap the earbud again to transcribe and send.")

    def move(self, direction):
        view = ChatView()
        view.current_row()
        if self.recording_row is not None:
            self.observe_composer(view.composer())
            if self.recording_row is not None:
                raise RuntimeError("Finish dictation before switching chats.")
        target = view.current + (-1 if direction == "up" else 1)
        if 0 <= target < len(view.rows):
            row = view.rows[target]
            name = row.get_name()
            click(row)
            if self.show_title is not None:
                self.show_title(name)
            say(f"Opened {name}.")
        else:
            say(f"No chat {direction} from the current row.")

    def cancel(self):
        if self.recording_row is None:
            return
        view = ChatView()
        if view.current_row() == self.recording_row:
            button = view.composer().get(CANCEL)
            if button is not None:
                click(button)
                say("Canceled the unfinished dictation.")


def run_actions(commands, stop, show_title, audio_events):
    actions = ChatActions(show_title, audio_events)
    # AT-SPI and the GLib bus that dispatches its updates share this thread.
    # The device listener relays events independently and never calls GLib.
    context = GLib.MainContext.default()
    refresh_at = time.monotonic()
    try:
        while not stop.is_set():
            while not stop.is_set() and context.pending():
                context.iteration(False)
            wait = min(0.1, max(0, refresh_at - time.monotonic()))
            try:
                action, timestamp = commands.get(timeout=wait)
            except queue.Empty:
                if time.monotonic() < refresh_at or stop.is_set():
                    continue
                try:
                    view = ChatView()
                    if show_title is not None:
                        show_title(view.current_row().get_name())
                    actions.observe_composer(view.composer())
                except (GLib.Error, RuntimeError):
                    if show_title is not None:
                        show_title("ChatGPT")
            else:
                if stop.is_set():
                    break
                try:
                    if action == "dictation":
                        actions.dictation(timestamp)
                    else:
                        actions.move(action)
                except (GLib.Error, RuntimeError) as exc:
                    say(str(exc))
            refresh_at = time.monotonic() + (0.75 if actions.mic_started_at is not None else 1.5)
    finally:
        stop.set()
        try:
            actions.cancel()
        except (GLib.Error, RuntimeError) as exc:
            say(f"Check the ChatGPT composer for an unfinished dictation. {exc}")


def add_device(selector, name, path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    relay = None
    try:
        if name == MOUSE:
            relay = MouseRelay(fd)
        try:
            fcntl.ioctl(fd, EVIOCGRAB, 1)
        except OSError as exc:
            if exc.errno == errno.EBUSY:
                raise RuntimeError(f"{name} is already in use. Release it in the other input tool.") from exc
            raise
        selector.register(fd, selectors.EVENT_READ, (name, relay))
    except BaseException:
        os.close(fd)
        if relay is not None:
            relay.close()
        raise
    say(f"Connected {name}.")


def remove_device(selector, fd):
    name, relay = selector.unregister(fd).data
    os.close(fd)
    if relay is not None:
        relay.close()
    say(f"Released {name}.")


def dispatch(kind, code, value, relay, commands):
    if relay is not None:
        if kind == EV_KEY and code in THUMB:
            if value == 1:
                commands.put((THUMB[code], time.monotonic()))
        else:
            relay.write(kind, code, value)
    elif kind == EV_KEY and code in MEDIA and value == 1:
        commands.put(("dictation", time.monotonic()))


def listen(commands, stop):
    ready = False
    with selectors.DefaultSelector() as selector:
        scan_at = 0.0
        try:
            while not stop.is_set():
                now = time.monotonic()
                if now >= scan_at:
                    scan_at = now + 1
                    connected = {key.data[0] for key in selector.get_map().values()}
                    for name, path in devices().items():
                        if name not in connected:
                            add_device(selector, name, path)
                    if not ready:
                        signal_ready()
                        ready = True
                for key, _ in selector.select(0.2):
                    try:
                        raw = os.read(key.fd, EVENT.size * 128)
                        if not raw:
                            raise OSError(errno.ENODEV, "Input disconnected.")
                        _, relay = key.data
                        for _, _, kind, code, value in EVENT.iter_unpack(raw):
                            if kind == EV_SYN and code == SYN_DROPPED:
                                # Rebuild the relay so a lost release cannot leave a button held.
                                raise OSError(errno.ENODEV, "Input overflowed.")
                            dispatch(kind, code, value, relay, commands)
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        if exc.errno not in (errno.ENODEV, errno.EIO):
                            raise
                        remove_device(selector, key.fd)
        finally:
            for fd in list(selector.get_map()):
                remove_device(selector, fd)


def check():
    for name in (HEADSET, MOUSE):
        path = devices().get(name)
        say(f"{name}: {path if path and os.access(path, os.R_OK) else 'unavailable'}")
    uinput = os.access("/dev/uinput", os.W_OK)
    say(f"Mouse relay access: {'ready' if uinput else 'unavailable'}")
    view = ChatView(wait_for_sidebar=True)
    row = view.current_row()
    say(f"Current chat: {row.get_name()} ({view.current + 1} of {len(view.rows)} sidebar chats)")
    controls = view.composer(wait=True)
    available = sorted(controls)
    say("Native dictation controls: " + (", ".join(available) or "unavailable"))
    return 0 if available and uinput else 1


def signal_ready():
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
        connection.sendto(b"READY=1", address)


def notify(message):
    if executable := shutil.which("notify-send"):
        subprocess.run([executable, "ChatGPT controls", message], check=False)


def toggle():
    lock_path = Path(os.environ["XDG_RUNTIME_DIR"]) / "chatgpt-controls-toggle.lock"
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = subprocess.check_output(
            ["systemctl", "--user", "show", "--property=ActiveState", "--value", UNIT],
            text=True,
        ).strip()
        if state in {"active", "activating", "reloading"}:
            subprocess.run(["systemctl", "--user", "stop", UNIT], check=True)
            notify("Off")
            return
        try:
            subprocess.run(
                ["systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}",
                 "--description=Keyboard Switcher ChatGPT controls",
                 "--service-type=notify", "--property=TimeoutStartSec=12s",
                 "--property=TimeoutStopSec=10s", sys.executable,
                 str(Path(__file__).resolve()), "run"],
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            log = subprocess.run(
                ["journalctl", "--user", "--unit", UNIT, "--output=cat", "--no-pager", "-n", "12"],
                text=True, capture_output=True, check=False,
            ).stdout.splitlines()
            detail = next((line.removeprefix("ChatGPT controls: ") for line in reversed(log)
                           if line.startswith("ChatGPT controls: ")), None)
            raise RuntimeError(detail or f"Could not start. Run journalctl --user -u {UNIT} for details.") from exc
        notify("On")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=("run", "toggle"), default="run")
    parser.add_argument("--check", action="store_true", help="Check setup without activating or grabbing anything.")
    parser.add_argument("--test-audio", action="store_true", help="Play both pings and a sample announcement through the RONIN earbuds.")
    args = parser.parse_args()
    try:
        if args.action == "toggle":
            toggle()
            return 0
        if args.test_audio:
            output = earbuds_output()
            if not output:
                raise RuntimeError("The RONIN EMINENCE audio output is unavailable.")
            play_pcm(output, *ping("start"))
            time.sleep(0.35)
            play_pcm(output, *ping("stop"))
            time.sleep(0.35)
            play_pcm(output, *Speech().synthesize("Chat complete. Audio test."))
            return 0
        Atspi.init()
        Atspi.set_timeout(1000, 2000)
        if args.check:
            return check()
        if check():
            raise RuntimeError("Open a chat with Dictate available and check /dev/uinput access.")
        stop = threading.Event()
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, lambda *_: stop.set())
        commands = queue.SimpleQueue()
        audio_events = queue.SimpleQueue()
        lock = Path(os.environ["XDG_RUNTIME_DIR"]) / "chatgpt-controls.lock"
        with lock.open("a") as handle, ThreadPoolExecutor(max_workers=3) as executor:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("ChatGPT controls is already running.") from None
            try:
                indicator = ChatTitleIndicator()
            except GLib.Error as exc:
                say(f"Top-bar title unavailable: {exc.message}")
                indicator = None
            show_title = indicator.show_title if indicator else None
            listener = executor.submit(listen, commands, stop)
            listener.add_done_callback(lambda _: stop.set())
            executor.submit(watch_completions, audio_events, stop)
            executor.submit(run_audio, audio_events, stop)
            if os.environ.get("NOTIFY_SOCKET"):
                say("Controls running as a user service.")
            else:
                say("Controls running. Press Ctrl+C in this terminal to stop.")
            try:
                run_actions(commands, stop, show_title, audio_events)
            finally:
                stop.set()
                try:
                    listener.result()
                finally:
                    if indicator is not None:
                        indicator.close()
        return 0
    except (GLib.Error, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"ChatGPT controls: {exc}", file=sys.stderr)
        if args.action == "toggle":
            notify(f"Could not toggle. {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
