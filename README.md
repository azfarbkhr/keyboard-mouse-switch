# Keyboard & Mouse Switch

Share a keyboard and mouse with a second computer on your local network. Either
computer can run Windows or Linux, and the receiver uses its own screen.

## Windows setup

Run these commands in PowerShell from the project folder:

```powershell
uv sync
uv run python main.py
```

The app opens a dashboard in your default browser. You can also launch it with
`start.bat` or an existing desktop shortcut. Use **Exit switch** to stop the
local service. The dashboard is available only on this computer.

## Linux setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and use
managed Python 3.13 on Ubuntu:

```bash
uv python install 3.13
uv sync --locked --python "$(uv python find --managed-python 3.13)"
```

On Ubuntu or Debian with system Python 3.10, install `build-essential`,
`python3-dev`, and `linux-libc-dev` before syncing so uv can build evdev.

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

## Use the switch

1. On the computer receiving input, open the dashboard and select
   **Start Receiver**. Choose its Wi-Fi IPv4 address and select **Copy pairing
   code**. Use `ipconfig` on Windows or `ip -4 addr` on Linux to identify the
   active adapter if needed.
2. On the keyboard and mouse computer, select **Start Controller**. Paste
   the code copied from the receiver and select **Pair and connect**. Share the
   code only with someone who should be able to control the receiver.
3. Select **Switch to receiver**. Press **Ctrl + Alt + Space** to return to
   this computer. **Switch role** stops the current role. Either PC can be
   the controller or the receiver.
4. When starting Controller, the switch tries the most recently connected
   receiver. Use **Saved receivers** and **Connect** to retry or pick another.
   If a receiver's IP changes, copy and paste a fresh code.

On private Wi-Fi, the receiver needs inbound TCP port 45839. Scope its Windows
Firewall rule to the controller's Wi-Fi IPv4 address using the firewall
example below. Use the port-specific rule if Windows prompts for a broad Python
firewall exception. Guest Wi-Fi or client isolation can prevent connections.

The code bundles the address, port, certificate fingerprint, and original
pairing secret. The controller checks the fingerprint before sending the
secret. Existing saved pairings are compatible. Windows protects them with
user-bound data protection at `%LOCALAPPDATA%\KeyboardMouseSwitch\pairing.bin`.
Linux stores them at `$XDG_STATE_HOME/keyboard-mouse-switch/pairing.json`
(default `~/.local/state/keyboard-mouse-switch/pairing.json`).

The receiver identity and secret live in `receiver-data`. Keep that folder
private. To rotate them, stop the receiver and move the folder out of the
project before restarting. Each controller then needs a fresh code.

The switch needs an interactive desktop. Windows secure screens, elevated
application windows, and some apps that use raw input can reject forwarded
input. Test with a local keyboard or mouse available on the receiver. If
disconnect detection is delayed, **Ctrl + Alt + Space** returns control
immediately on the controller.

## Codex Network on two Windows PCs

Open the same dashboard on both PCs. It discovers other instances of Codex
Network on the local IPv4 subnet, including PCs plugged into the router with
Ethernet. The PC that starts a new connection hosts the task directory
automatically. Once connected, either PC can send tasks. The host needs to
stay online for the group to exchange them.

### Start and connect

On each PC, in PowerShell from the project directory:

```powershell
uv sync --locked --extra agents
codex login status
uv run --locked --extra agents python agents.py
```

If signed out, run `codex login` as the same Windows user. The first time on
each PC, use **Enable LAN access** in the dashboard and approve the Windows
administrator prompt if prompted. The helper allows inbound UDP 45843 and TCP
45840 from the local IPv4 subnet on Windows **Private** network profiles.
Set your trusted home Wi-Fi or Ethernet connection to **Private** in Windows
Network Settings if the PCs can’t see each other. Guest Wi-Fi may isolate
devices even when the network names match.

In **Devices**, select **Connect** beside the other computer. On the other
computer, select **Accept** under **Connection requests**. Only one person
needs to send the request. Each PC remembers the connection. A new PC can ask
to join an existing group by selecting a connected computer.

Only computers running Codex Network announce themselves. The app restricts
connection requests to its local subnet, and a new PC needs acceptance before
it can send tasks. Approve only a computer you recognize. There is no
automatic approval for unknown computers.

The browser dashboard and MCP server stay local to each PC. On a PC with
several network adapters, **Settings** shows which address the app is using.
To choose a different adapter, restart with
`python agents.py --lan-address YOUR_LOCAL_IPV4` through the same uv command.

### Smoke test both directions

1. Under **Settings → Worker workspace**, choose the local folder where each
   PC should run delegated work. The receiving PC controls permissions.
   **Read only** is the default. Choose **Workspace write** on that PC when
   approved peers should be able to delegate file edits. Each prompt starts a
   fresh SDK thread using the receiving PC's Codex account and configured
   tools. A task requiring an unavailable tool or an approval can report that
   limit in its response.
2. In PC A’s dashboard, select **Send prompt** next to PC B. Ask it to read
   a known file in its workspace and return a specific detail. Open the result
   in **Activity**, then repeat from PC B to PC A with a different prompt.
3. To delegate from Codex, register the local MCP server once from the project
   directory on each PC. Absolute paths let Codex start the server from any
   workspace:

   ```powershell
   $agentPython = (Resolve-Path '.venv\Scripts\python.exe').Path
   $agentMcp = (Resolve-Path '.\agent_mcp.py').Path
   codex mcp add agent_network -- "$agentPython" "$agentMcp"
   codex mcp list
   ```

4. Start a fresh interactive Codex session on PC A. Ask it to use
   `agent_network` to find PC B with `list_peers`, call
   `submit_task(peer_id, prompt)`, and fetch the response with
   `get_task(task_id)`. Approve the MCP call if prompted. Repeat from PC B
   to PC A. Restart both dashboards after upgrading so the host and workers
   all understand custom prompts. Existing pairings and task history carry over.

The host keeps task history in `%LOCALAPPDATA%\CodexAgentNetwork`. To stop the
local service and retain the connection, use **Stop** in the browser or press
**Ctrl+C** in PowerShell. A running task whose worker stops is marked failed
after its deadline.

Tailscale, phone chat notifications, and additional agent runtimes are
follow-on integrations.
