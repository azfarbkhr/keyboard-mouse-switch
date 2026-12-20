const $ = (id) => document.getElementById(id);
const localKey = document.querySelector('meta[name="local-key"]').content;

async function api(path, data) {
  const query = path === "control" || !data ? "" : "?" + new URLSearchParams(data);
  const response = await fetch("/api/" + path + query, {
    method: data ? "POST" : "GET",
    headers: {"X-Local-Key": localKey, "Content-Type": "application/json"},
    body: path === "control" ? JSON.stringify(data) : undefined,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.detail || "The dashboard could not complete the request.");
  }
  return response.json();
}

function options(id, values) {
  const select = $(id);
  if (JSON.stringify(values) === select.dataset.options) return;
  const previous = select.value;
  select.replaceChildren(...values.map(([value, label]) => new Option(label, value)));
  if (values.some(([value]) => value === previous)) select.value = previous;
  select.dataset.options = JSON.stringify(values);
}

async function refresh() {
  const state = await api("state");
  if ($("status").textContent !== state.status) $("status").textContent = state.status;
  $("roles").hidden = state.role !== null;
  $("controller").hidden = state.role !== "controller";
  $("receiver").hidden = state.role !== "receiver";
  $("switch-role").hidden = !state.role;
  if (state.role === "controller") {
    options("saved", state.saved.map((label, i) => [String(i), label]));
    $("connect-saved").disabled = state.connected || state.connecting || !state.saved.length;
    $("pair").disabled = state.connected || state.connecting;
    $("disconnect").disabled = !state.connected;
    $("remote").disabled = !state.connected || state.remote;
    $("local").disabled = !state.remote;
    $("scroll").value = state.scroll + "%";
  } else if (state.role === "receiver") {
    options("address", state.addresses.map((ip) => [ip, ip]));
    $("copy").disabled = !state.ready || !state.addresses.length;
  }
}

function error(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

function run(action) {
  return async () => {
    error("");
    try {
      await action();
      await refresh();
    } catch (err) {
      error(err.message);
    }
  };
}

async function control(action, value = "") {
  await api("control", {action, value});
}

for (const button of document.querySelectorAll("[data-role]")) {
  button.onclick = run(async () => {
    $("code").value = "";
    $("code").hidden = $("code-label").hidden = true;
    await api("role", {role: button.dataset.role});
  });
}
$("connect-saved").onclick = run(() => control("saved", $("saved").value));
$("pair").onclick = run(async () => {
  await control("pair", $("pairing").value);
  $("pairing").value = "";
});
for (const action of ["remote", "local", "disconnect"]) {
  $(action).onclick = run(() => control(action));
}
$("scroll").onchange = run(() => control("scroll", $("scroll").value.replace("%", "")));
$("address").onchange = () => {
  $("code").value = "";
  $("code").hidden = $("code-label").hidden = true;
};
$("copy").onclick = run(async () => {
  const result = await api("invite", {host: $("address").value});
  $("code").value = result.code;
  $("code").hidden = $("code-label").hidden = false;
  try {
    await navigator.clipboard.writeText(result.code);
    $("copy").textContent = "Copied";
    setTimeout(() => {$("copy").textContent = "Copy pairing code";}, 1500);
  } catch {
    $("code").select();
  }
});
let closed = false;
$("exit").onclick = async () => {
  try {
    await api("shutdown", {});
    closed = true;
    $("status").textContent = "Switch stopped. You can close this tab.";
    for (const element of document.querySelectorAll("button, input, select")) element.disabled = true;
  } catch (err) {
    error(err.message);
  }
};
async function poll() {
  if (closed) return;
  try { await refresh(); } catch { $("status").textContent = "Local switch is unavailable."; }
  setTimeout(poll, 800);
}
poll();
window.addEventListener("pagehide", () => {
  if (!closed && !$("local").disabled && !$("controller").hidden) {
    fetch("/api/control", {
      method: "POST", keepalive: true,
      headers: {"X-Local-Key": localKey, "Content-Type": "application/json"},
      body: JSON.stringify({action: "local"}),
    }).catch(() => {});
  }
});
