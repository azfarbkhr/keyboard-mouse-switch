"""Store remembered pairings in the current user's local state directory."""
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile


class DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def pairing_path():
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "KeyboardMouseSwitch" / "pairing.bin"
    state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    if not state_home.is_absolute():
        state_home = Path.home() / ".local" / "state"
    return state_home / "keyboard-mouse-switch" / "pairing.json"


def _protect(data, decrypt=False):
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data, len(data))
    source = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = DataBlob()
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    operation.argtypes = [ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob)]
    operation.restype = wintypes.BOOL
    # CRYPTPROTECT_UI_FORBIDDEN: never trigger a credential dialog from a worker.
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel.LocalFree(result.pbData)


def read_private_json(path, default):
    if not path.exists():
        return default
    data = path.read_bytes()
    if sys.platform == "win32":
        data = _protect(data, decrypt=True)
    return json.loads(data.decode("utf-8"))


def load_pairings():
    data = read_private_json(pairing_path(), [])
    # Accept the original single-pairing format too.
    items = data if isinstance(data, list) else [data]
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("host"), str)
                or type(item.get("port")) is not int or not 1 <= item["port"] <= 65535
                or not isinstance(item.get("pin"), str) or not isinstance(item.get("secret"), str)):
            raise ValueError("Invalid saved pairing")
    return items


def save_pairing(host, port, pin, secret):
    # Do not overwrite a damaged store: the user can remove or recover it explicitly.
    items = load_pairings()
    normalize = lambda value: value.replace(":", "").replace(" ", "").upper()
    items = [item for item in items if normalize(item["pin"]) != normalize(pin)]
    items.insert(0, {"host": host, "port": port, "pin": pin, "secret": secret})
    write_private_json(pairing_path(), items)
    return items


def write_private_json(path, data):
    stored = json.dumps(data).encode("utf-8")
    if sys.platform == "win32":
        stored = _protect(stored)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = NamedTemporaryFile(dir=path.parent, delete=False)
    temp_path = Path(temp.name)
    try:
        with temp:
            temp.write(stored)
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)
