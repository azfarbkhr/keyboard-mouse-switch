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

Both PCs run the same FastAPI dashboard and Codex worker. Either can host the
shared directory. The host must stay online for PCs to discover each other
and exchange tasks. The first release supports **Summarize sample** for a
UTF-8 file of up to 16 KB chosen on the receiving PC. The worker uses the
Python Codex SDK with a read-only thread and sends the chosen file's contents
to Codex for summarization.

### Set up both PCs

From PowerShell in the project folder on **each** PC, run:

```powershell
uv sync --locked --extra agents
codex login status
uv run --locked --extra agents python agents.py
```

If signed out, run `codex login` as the same Windows user and then start the
dashboard. In **Local sample**, paste the absolute path to the project folder
as **Workspace folder**, enter `agent-sample.txt` as **Sample path inside
workspace**, and click **Save sample**. Make the local files distinguishable
for the smoke test, for example by adding “Marker ALPHA” on PC A and “Marker
BRAVO” on PC B.

### Host, pair, and check connectivity

1. In each dashboard, copy the Wi-Fi IPv4 address from **This PC’s IPv4
   address**. If several addresses appear, run `ipconfig` to identify the
   Wi-Fi adapter. Use a trusted network set to **Private** in Windows.
2. On the chosen host, enter a computer name in the agent dashboard, select
   its Wi-Fi address, enter the other PC's address in **Allowed peer IPv4
   addresses**, and select **Start directory**.
3. In an elevated PowerShell window on the host, replace the example IPs
   with your actual addresses and run:

   ```powershell
   $directoryHostIp = '192.168.1.20'
   $directoryPeerIp = '192.168.1.21'
   New-NetFirewallRule -DisplayName 'Codex Network - Wi-Fi peer' `
     -Direction Inbound -Action Allow -Protocol TCP -LocalPort 45840 `
     -LocalAddress $directoryHostIp -RemoteAddress $directoryPeerIp -Profile Private
   ```

   For the switch, run the same command on its receiver with TCP port 45839,
   a distinct display name, and the receiver and controller IPs.
4. From the other PC, run this with the actual host address and confirm
   `TcpTestSucceeded : True`.

   ```powershell
   Test-NetConnection -ComputerName 192.168.1.20 -Port 45840
   ```

5. On the host, select **Copy new pairing code** and transfer the code
   directly to the intended PC. On that PC, enter its own name, paste the
   code, and select **Join directory**. The code expires in 10 minutes and
   works once. Both PCs should show **Online** and **Ready**. Future launches
   remember the membership.
6. To add more PCs, update the host's **Allowed peer IPv4 addresses** and
   its firewall rule, then generate a code for each PC. The directory listens
   on the selected Wi-Fi address. The browser dashboard and MCP server stay
   local to each PC.

The host stores its identity and SQLite task history in
`%LOCALAPPDATA%\CodexAgentNetwork`. The membership settings use user-bound
Windows data protection. Keep the state folder private. Use **Stop agent
utility** or press **Ctrl+C** to stop the worker and keep the registration.
A running task whose worker stops is marked failed after its deadline.

### Smoke test the browser and MCP

1. On PC A, select **Summarize sample** in PC B's row. Verify that the task
   gets an ID and reaches **completed**. Select **View** and check for PC B's
   marker. Repeat from PC B to PC A and check for PC A's marker.
2. Register the local MCP server from the project folder on **each** PC. The
   absolute paths let Codex start it from any workspace.

   ```powershell
   $agentPython = (Resolve-Path '.venv\Scripts\python.exe').Path
   $agentMcp = (Resolve-Path '.\agent_mcp.py').Path
   codex mcp add agent_network -- "$agentPython" "$agentMcp"
   codex mcp list
   ```

3. Restart Codex on PC A in the desktop app or interactive terminal. Ask it
   to use `agent_network` to list PCs, submit a sample summary to PC B, and
   get the result by task ID. Approve the MCP call if prompted. If the task is
   queued or running, have Codex check the same ID again after a few seconds.
   Verify PC B's sample marker in the response. Repeat from PC B to PC A.

Tailscale, phone chat notifications, and additional agent runtimes are
follow-on integrations.
