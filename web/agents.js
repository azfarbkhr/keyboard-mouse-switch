const $ = (id) => document.getElementById(id);
const key = document.querySelector('meta[name="local-key"]').content;
let loaded = false;
let selectedTask = null;
let closed = false;
let updating = false;
let wasHosting = false;
let displayedAddresses;

async function api(path, data) {
  const response = await fetch("/api/" + path, {
    method: data ? "POST" : "GET",
    headers: {"X-Local-Key": key, "Content-Type": "application/json"},
    body: data ? JSON.stringify(data) : undefined,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : "Check your setup fields and try again.");
  }
  return response.json();
}

function showError(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

function run(action) {
  return async () => {
    if (updating) return;
    updating = true;
    showError("");
    try {
      await action();
      if (!closed) await refresh();
    } catch (err) {
      showError(err.message);
    } finally {
      updating = false;
    }
  };
}

function cell(row, text) {
  const td = row.insertCell();
  if (text !== undefined) td.textContent = text;
  return td;
}

function button(label, action) {
  const element = document.createElement("button");
  element.textContent = label;
  element.onclick = run(action);
  return element;
}

function updateTable(id, data, populate) {
  const table = $(id);
  const fingerprint = JSON.stringify(data);
  if (table.dataset.rows === fingerprint) return;
  const rows = document.createDocumentFragment();
  for (const dataRow of data) {
    const row = document.createElement("tr");
    populate(row, dataRow);
    rows.append(row);
  }
  table.replaceChildren(rows);
  table.dataset.rows = fingerprint;
}

function showLocalAddresses(addresses) {
  const fingerprint = JSON.stringify(addresses);
  if (displayedAddresses === fingerprint) return;
  displayedAddresses = fingerprint;

  const selector = $("address");
  const previous = selector.value;
  selector.replaceChildren(...addresses.map((ip) => new Option(ip)));
  if (addresses.includes(previous)) selector.value = previous;
  $("host").disabled = !addresses.length;

  const container = $("local-ips");
  if (!addresses.length) {
    container.textContent = "No local IPv4 address found.";
    return;
  }
  container.replaceChildren(...addresses.map((ip) => {
    const item = document.createElement("div");
    item.className = "local-ip";
    const address = document.createElement("code");
    address.textContent = ip;
    const copy = document.createElement("button");
    copy.textContent = "Copy";
    copy.setAttribute("aria-label", "Copy " + ip);
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(ip);
        copy.textContent = "Copied";
        setTimeout(() => {copy.textContent = "Copy";}, 1500);
      } catch {
        showError("Could not use the clipboard. Select and copy the displayed address.");
      }
    };
    item.append(address, copy);
    return item;
  }));
}

async function refresh() {
  const state = await api("state");
  const status = state.status + (state.endpoint ? " · " + state.endpoint : "");
  if ($("status").textContent !== status) $("status").textContent = status;
  showLocalAddresses(state.addresses);
  $("setup").hidden = Boolean(state.member);
  $("invitations").hidden = !state.hosted;
  if (state.hosted && !wasHosting) $("allowed-peers").value = state.allowed_peers;
  wasHosting = state.hosted;
  $("leave").hidden = !state.member;
  $("directory").hidden = !state.member;
  if (!loaded) {
    $("name").value = state.name;
    $("workspace").value = state.workspace;
    $("sample").value = state.sample;
    loaded = true;
  }
  if (!state.member) return;
  const [peers, history] = await Promise.all([api("peers"), api("history")]);
  const names = new Map(peers.map((peer) => [peer.id, peer.name]));
  updateTable("computers", peers.map((peer) => ({...peer, self: state.member === peer.id})), (row, peer) => {
    cell(row, peer.name + (peer.self ? " (this PC)" : ""));
    cell(row, peer.online ? "Online" : "Offline");
    cell(row, peer.online && peer.ready ? "Ready" : "Unavailable");
    const action = cell(row, "");
    if (!peer.self && peer.online && peer.ready) {
      action.append(button("Summarize sample", async () => {
        const task = await api("submit", {target: peer.id});
        selectedTask = task.id;
      }));
    }
  });
  updateTable("history", history.map((task) => ({
    ...task, from: names.get(task.source) || task.source, to: names.get(task.target) || task.target,
  })), (row, task) => {
    cell(row, task.id);
    cell(row, task.from);
    cell(row, task.to);
    cell(row, task.status);
    cell(row).append(button("View", async () => {selectedTask = task.id;}));
  });
  if (selectedTask) {
    const task = await api("task/" + encodeURIComponent(selectedTask));
    $("outcome").hidden = false;
    $("outcome-title").textContent = "Task " + task.id;
    $("result").textContent = task.result || task.status;
  }
}

$("host").onclick = run(() => api("host", {
  name: $("name").value, address: $("address").value, peers: $("peers").value,
}));
$("join").onclick = run(async () => {
  await api("join", {name: $("name").value, code: $("join-code").value});
  $("join-code").value = "";
});
$("save").onclick = run(() => api("sample", {workspace: $("workspace").value, sample: $("sample").value}));
$("save-peers").onclick = run(() => api("allowed-peers", {peers: $("allowed-peers").value}));
$("leave").onclick = run(async () => {
  await api("leave", {});
  $("invite").hidden = $("invite-label").hidden = $("outcome").hidden = true;
  $("invite").value = "";
  selectedTask = null;
});
$("copy").onclick = run(async () => {
  const invite = await api("invite", {});
  $("invite").value = invite.code;
  $("invite").hidden = $("invite-label").hidden = false;
  try {
    await navigator.clipboard.writeText(invite.code);
    $("copy").textContent = "Copied";
    setTimeout(() => {$("copy").textContent = "Copy new pairing code";}, 1500);
  } catch {
    $("invite").select();
  }
});
$("exit").onclick = run(async () => {
  await api("shutdown", {});
  closed = true;
  $("status").textContent = "Agent utility stopped. You can close this tab.";
  for (const element of document.querySelectorAll("button, input, select")) element.disabled = true;
});

async function poll() {
  if (closed) return;
  if (!updating) {
    updating = true;
    try {
      await refresh();
    } catch (err) {
      $("status").textContent = err.message;
    } finally {
      updating = false;
    }
  }
  setTimeout(poll, 1200);
}
poll();
