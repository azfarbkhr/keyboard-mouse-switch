const $ = (id) => document.getElementById(id);
const key = document.querySelector('meta[name="local-key"]').content;
let loaded = false;
let localAddress = "";
let selectedTask = null;
let promptTarget = null;
let closed = false;
let mutating = false;
let page = "devices";
let refreshId = 0;
let firewallNoticeUntil = 0;

async function api(path, data) {
  const response = await fetch("/api/" + path, {
    method: data ? "POST" : "GET",
    headers: {"X-Local-Key": key, "Content-Type": "application/json"},
    body: data ? JSON.stringify(data) : undefined,
    signal: AbortSignal.timeout(9000),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : "Could not complete this request.");
  }
  return response.json();
}

function text(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function message(id, value) {
  text($(id), value);
  $(id).hidden = !value;
}

function run(action) {
  return async () => {
    if (mutating || closed) return;
    mutating = true;
    message("error", "");
    try {
      await action();
      if (!closed) await refresh();
    } catch (error) {
      message("error", error.message);
    } finally {
      mutating = false;
    }
  };
}

function button(label, action, primary = false) {
  const element = document.createElement("button");
  element.textContent = label;
  if (primary) element.className = "primary";
  element.onclick = run(action);
  return element;
}

function deviceRow(name, label, buttons = []) {
  const row = document.createElement("div");
  row.className = "device-row";
  const icon = document.createElement("div");
  icon.className = "device-symbol";
  icon.setAttribute("aria-hidden", "true");
  const info = document.createElement("div");
  info.className = "device-info";
  const title = document.createElement("strong");
  title.textContent = name;
  const detail = document.createElement("small");
  detail.textContent = label;
  info.append(title, detail);
  const actions = document.createElement("div");
  actions.className = "device-actions";
  actions.append(...buttons);
  row.append(icon, info, actions);
  return row;
}

function render(id, values, create) {
  const container = $(id);
  const version = JSON.stringify(values);
  if (container.dataset.version === version) return;
  container.replaceChildren(...values.map(create));
  container.dataset.version = version;
}

function view(name) {
  page = name;
  for (const panel of document.querySelectorAll("[data-page]")) panel.hidden = panel.id !== name;
  for (const tab of document.querySelectorAll("[data-view]")) {
    if (tab.dataset.view === name) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
}

function renderDiscovery(local, nearby) {
  text($("discovery-state"), local.discovery ? "Discovery active" : "Discovery unavailable");
  text($("discovery-title"), local.discovery ? "Looking for nearby PCs" : "Local discovery is unavailable");
  text($("discovery-help"), local.discovery
    ? "Open Codex Network on the other computer. Wi-Fi and Ethernet both work on the same local network."
    : local.status);
  $("connection-light").classList.toggle("online", local.discovery);
  text($("local-name"), local.name);
  text($("local-address"), local.address);
  text($("local-ip"), local.address || "Unavailable");
  localAddress = local.address;
  $("copy-ip").disabled = !localAddress;
  text($("worker-state"), local.status);
  message("notice", local.notice || (Date.now() < firewallNoticeUntil
    ? "Approve the Windows prompt. Use a Private profile on your trusted network."
    : ""));
  $("firewall-controls").hidden = !local.windows;
  $("lan-shortcut").hidden = !local.windows;
  $("leave").hidden = !local.member;

  $("request-panel").hidden = !nearby.incoming.length && !nearby.sent;
  render("requests", nearby.incoming, (row) => deviceRow(row.name, row.source + " · Wants to connect", [
    button("Decline", () => api("respond", {key: row.key, approved: false})),
    button("Accept", () => api("respond", {key: row.key, approved: true}), true),
  ]));
  $("outgoing").hidden = !nearby.sent;
  render("outgoing", nearby.sent ? [nearby.sent] : [], (row) => deviceRow(row.name, "Waiting for acceptance", [
    button("Cancel", () => api("cancel", {})),
  ]));

  const found = nearby.devices.filter((device) => !local.group || device.group !== local.group);
  $("discovery-empty").hidden = Boolean(found.length);
  render("nearby", found.map((device) => ({...device, seen: undefined,
    connectable: !nearby.sent && !(device.group && local.group),
  })).sort((a, b) => a.name.localeCompare(b.name)), (device) => deviceRow(
    device.name, device.host + (device.group ? " · Connected to a network" : " · Available"),
    device.connectable ? [button("Connect", () => api("connect", {pin: device.pin}), true)] : [],
  ));
}

function renderTasks(local, peers, history) {
  const devices = peers.filter((device) => device.id !== local.member);
  $("connected-empty").hidden = Boolean(devices.length);
  render("connected", devices, (peer) => deviceRow(peer.name,
    !peer.online ? "Offline" : peer.prompt_ready ? "Ready for prompts" : "Online · Prompt tasks unavailable",
    peer.online && peer.prompt_ready ? [button("Send prompt", () => {
      promptTarget = peer.id;
      text($("prompt-title"), "Send a prompt to " + peer.name);
      $("task-input").value = "";
      message("prompt-error", "");
      $("prompt-dialog").showModal();
    }, true)] : [],
  ));

  const names = new Map(peers.map((peer) => [peer.id, peer.id === local.member ? "This PC" : peer.name]));
  $("history-empty").hidden = Boolean(history.length);
  render("history", history.map((task) => ({
    ...task, from: names.get(task.source) || "Former peer", to: names.get(task.target) || "Former peer",
  })), (task) => deviceRow(task.preview || "Sample summary",
    task.from + " → " + task.to + " · " + task.status, [
    button("View", async () => {selectedTask = task.id;}),
  ]));
}

async function refresh() {
  const ticket = ++refreshId;
  const [local, nearby] = await Promise.all([api("state"), api("nearby")]);
  if (closed || ticket !== refreshId) return;
  renderDiscovery(local, nearby);
  if (!loaded) {
    $("workspace").value = local.workspace;
    $("sample").value = local.sample;
    $("worker-mode").value = local.worker_mode || "read-only";
    loaded = true;
  }
  let peers = [];
  let history = [];
  if (local.member) {
    try {
      [peers, history] = await Promise.all([api("peers"), api("history")]);
    } catch {
      if (ticket === refreshId) text($("worker-state"), "Waiting to reconnect to the network.");
    }
  }
  if (closed || ticket !== refreshId) return;
  if (peers.some((peer) => !("prompt_ready" in peer))) {
    message("notice", "Update and restart Codex Network on the PC hosting the directory to send prompts.");
  }
  renderTasks(local, peers, history);
  if (selectedTask && page === "activity" && peers.length) {
    const result = await api("task/" + encodeURIComponent(selectedTask));
    if (ticket !== refreshId) return;
    $("outcome").hidden = false;
    text($("outcome-title"), "Task " + result.id);
    $("task-prompt").hidden = !result.prompt;
    text($("task-prompt-text"), result.prompt || "");
    text($("result"), result.result || result.status);
  }
}

for (const tab of document.querySelectorAll("[data-view]")) tab.onclick = () => view(tab.dataset.view);
const enableLan = run(async () => {
  await api("firewall", {});
  firewallNoticeUntil = Date.now() + 15000;
});
$("lan-shortcut").onclick = enableLan;
$("firewall").onclick = enableLan;
$("copy-ip").onclick = run(async () => {
  await navigator.clipboard.writeText(localAddress);
  text($("copy-ip"), "Copied");
  setTimeout(() => text($("copy-ip"), "Copy address"), 1500);
});
$("save").onclick = run(async () => {
  await api("sample", {workspace: $("workspace").value, sample: $("sample").value, mode: $("worker-mode").value});
  text($("save"), "Workspace saved");
  setTimeout(() => text($("save"), "Save workspace"), 1800);
});
$("prompt-form").onsubmit = (event) => {
  event.preventDefault();
  run(async () => {
    message("prompt-error", "");
    $("prompt-send").disabled = true;
    $("prompt-cancel").disabled = true;
    try {
      selectedTask = (await api("submit", {target: promptTarget, prompt: $("task-input").value})).id;
      $("prompt-dialog").close();
      view("activity");
    } catch (error) {
      message("prompt-error", error.message);
    } finally {
      $("prompt-send").disabled = false;
      $("prompt-cancel").disabled = false;
    }
  })();
};
$("prompt-cancel").onclick = () => $("prompt-dialog").close();
$("leave").onclick = run(async () => {
  await api("leave", {});
  selectedTask = null;
  $("outcome").hidden = true;
  view("devices");
});
$("exit").onclick = run(async () => {
  await api("shutdown", {});
  closed = true;
  message("notice", "Codex Network stopped. You can close this tab.");
  for (const control of document.querySelectorAll("button, input, select, textarea")) control.disabled = true;
});

async function poll() {
  if (closed) return;
  if (!mutating) {
    try {
      await refresh();
    } catch (error) {
      message("error", error.message);
    }
  }
  setTimeout(poll, 1300);
}
poll();
