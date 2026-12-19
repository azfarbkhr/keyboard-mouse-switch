# Keyboard & Mouse Switch

Share a keyboard and mouse with a second computer on your local network. Either
computer can run Windows or Linux, and the receiver uses its own screen.

## Windows setup

Run these commands in PowerShell from the project folder:

```powershell
uv sync
uv run python main.py
```

You can also launch the app with `start.bat`.

## Linux setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and use
its managed Python 3.13, which includes Tkinter on Ubuntu:

```bash
uv python install 3.13
uv sync --locked --python "$(uv python find --managed-python 3.13)"
```

If you prefer Ubuntu's system Python, install `python3-tk` and use
`uv sync --locked --python /usr/bin/python3`. On Python 3.10, uv builds evdev
from source. On Ubuntu or Debian, install `build-essential python3-dev
linux-libc-dev` before syncing with Python 3.10.

Give your desktop user access to the devices needed for its role. The commands
below use temporary per-user ACLs. Install the `acl` package if `setfacl` is
missing. Access to these devices lets programs running as your user read or
inject desktop input, so grant access only to the devices you intend to use.

- **Controller:** Identify your keyboard and relative mouse in
  `/dev/input/by-id/`, `/dev/input/by-path/`, or `/proc/bus/input/devices`.
  Replace the example device paths below with the matching keyboard and mouse
  event devices. Omit the mouse path for keyboard-only forwarding.

  ```bash
  sudo setfacl -m "u:$USER:rw" /dev/input/event3 /dev/input/event7
  ```

- **Receiver:** Load the virtual input driver and grant access to its device.

  ```bash
  sudo modprobe uinput
  sudo setfacl -m "u:$USER:rw" /dev/uinput
  ```

Grant access again if a reboot or reconnection recreates the device. Run
the app as your regular desktop user:

```bash
uv run --locked python main.py
```

The Linux input backend works at the device level for both Wayland and X11.
On a Linux controller, use a relative mouse. Touchpad and touchscreen gestures
are outside the supported input set. If you reconnect a controller input device,
return to **Controller** and select **Receiver** again to capture it.

## GNOME desktop shortcuts

The `desktop/` directory contains the trackpad numpad and ChatGPT controls for
the Ubuntu workstation. Register their shortcuts from the repository root:

```bash
/usr/bin/python3 desktop/install-shortcuts.py
```

| Shortcut | Action |
| --- | --- |
| Super+Shift+N | Toggle the trackpad numpad. |
| Super+Shift+H | Toggle the ChatGPT desktop controls for the RONIN earbuds and Mi Mouse3C. |

Each shortcut starts a temporary user service. Press it again to stop the
service and release its input devices. Both services are off by default. The
ChatGPT service watches for chat completions while it is on.

For ChatGPT controls, open a chat with its sidebar visible. The service uses
Ubuntu's system Python with PyGObject and AT-SPI, read access to the two input
devices, and write access to `/dev/uinput`. Earbud audio uses PipeWire and
eSpeak NG. The GNOME AppIndicator extension displays the title in the top bar.
If ChatGPT controls and the switcher's controller both use the Mi Mouse3C,
release the mouse in one tool before starting the other.

```bash
/usr/bin/python3 desktop/chatgpt-controls.py --check
journalctl --user -u keyboard-switcher-chatgpt-controls.service -n 30
```

## Choose roles

On each machine, select **Controller** or **Receiver**. The **Switch Role**
button returns to the chooser.

### On the Receiver

Select **Start as Receiver** and keep the window open. It displays local IPv4 addresses, port, certificate fingerprint, and pairing secret (with **Copy** buttons). If several IPs are shown, choose the one belonging to the active network adapter; run `ipconfig` on Windows or `ip -4 addr` on Linux if unsure. The first run generates `receiver-data` locally. Keep its contents private; it is excluded from Git.

If Windows Firewall asks, allow Python access to **private networks**. If the connection times out, check the machines are on the same local network and that the firewall permits inbound TCP port 45839 on the receiver. Guest Wi-Fi or client isolation can prevent the devices from communicating.

### On the Controller

Select **Start as Controller**. The first time, enter the receiver IP address, port, certificate fingerprint, and pairing secret shown on the receiver. Check the fingerprint directly against the receiver's display: it pins the receiver's certificate and protects the secret and input stream from an impersonator. After a successful connection, the controller remembers the details and tries to reconnect to the most recently connected receiver automatically next time it starts. You can select another previously connected receiver from **Saved receivers**, then click **Connect**. Windows stores the pairing with user-bound Windows data protection in `%LOCALAPPDATA%\KeyboardMouseSwitch\pairing.bin`. Linux stores it as JSON with user-only file permissions in `$XDG_STATE_HOME/keyboard-mouse-switch/pairing.json` (default `~/.local/state/keyboard-mouse-switch/pairing.json`). The receiver keeps the same fingerprint and secret until its `receiver-data` is reset. If the receiver IP address changes, enter its new address and connect; the new address is remembered. If the receiver was not running when the controller started, start it and press **Connect** to retry.

Choose a **Scroll speed** on the controller (the default is 50%). Press **Connect**, then **Receiver**. Keyboard and mouse input now go to the receiver. Press **Ctrl + Alt + Space** to return control to the controller. Use the **Controller** button when controller control is active; the shortcut is needed while the receiver has the captured mouse. Close either app or disconnect to return control to the controller.

The shortcut releases forwarded keys and mouse buttons on the receiver. If a connection fails, the receiver also releases inputs once it detects the disconnect. If control does not return immediately after an unexpected network failure, use Ctrl + Alt + Space; an ordinary TCP connection may take time to detect a cable or Wi-Fi failure.

## Security and limitations

- The connection uses TLS with a pinned, self-signed certificate and a randomly generated pairing secret. The secret grants control of the receiver: share it only with trusted users. The listener binds to all local interfaces and accepts one connection at a time. Keep the receiver on a trusted private network.
- To forget the controller pairing, close the controller and delete the saved pairing file at the platform-specific path above. The `receiver-data` folder contains the private key and secret. Delete it while the receiver is stopped to generate a new identity and secret. Copy the new fingerprint and secret to the controller.
- This is a prototype. Windows secure screens, Ctrl+Alt+Delete, elevated application windows, some games and software that uses raw input may not accept forwarded input. Different keyboard layouts can affect characters. High-resolution scrolling is accumulated into whole wheel steps, so low scroll speeds can feel less smooth.
- The app needs an interactive desktop session on each machine. It forwards input only. Screen streaming, clipboard sharing, and automatic startup are outside its scope.
- Test the switch and shortcut with a second local mouse or keyboard available on the receiver. The shortcut only works when the controller is running and receiving keyboard input.
