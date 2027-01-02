// BlendStead dashboard: live fragments over SSE, actions, uploads. No dependencies.
"use strict";

const CHUNK_RETRIES = 3;

// ------------------------------------------------------------------ fragments
// Elements with data-fragment are re-fetched when a matching event arrives.
const pending = new Map();

function schedule(el, delay = 400) {
  const current = pending.get(el);
  if (current) {
    if (current.inFlight) current.refreshAgain = true;
    return;
  }
  const state = { inFlight: false, refreshAgain: false };
  pending.set(el, state);
  setTimeout(async () => {
    state.inFlight = true;
    try {
      await refresh(el);
    } finally {
      pending.delete(el);
      if (state.refreshAgain) schedule(el);
    }
  }, delay);
}

async function refresh(el) {
  if (el.dataset.stopWhenReady !== undefined && el.querySelector('[data-ready="yes"]')) return;
  let html;
  try {
    const resp = await fetch(el.dataset.fragment, { headers: { "X-Fragment": "1" } });
    if (resp.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname); return; }
    if (resp.status === 404 && el.dataset.job) { location.href = "/"; return; }
    if (!resp.ok) return;
    html = await resp.text();
  } catch { return; }
  if (html === el._last) return;
  // Replacing the list would close an open priority menu or drop a dragged job.
  if (el.querySelector(".dragging, [data-open]")) { el._stale = true; return; }
  const focused = el.contains(document.activeElement) ? document.activeElement.id : "";
  // Thumbnails already on screen should not replay their "develop" animation.
  const seen = new Set([...el.querySelectorAll("img")].map((img) => img.getAttribute("src")));
  el._last = html;
  el.innerHTML = html;
  for (const img of el.querySelectorAll("img")) {
    if (seen.has(img.getAttribute("src"))) img.classList.add("seen");
  }
  if (focused) document.getElementById(focused)?.focus({ preventScroll: true });
}

function matches(el, ev) {
  const types = (el.dataset.events || "").split(/\s+/);
  if (!types.includes(ev.type)) return false;
  if (el.dataset.job && ev.type !== "worker" && ev.job_id !== el.dataset.job) return false;
  if (el.dataset.project && ev.id !== el.dataset.project) return false;
  return true;
}

function connect() {
  const live = document.getElementById("live");
  const fragments = () => document.querySelectorAll("[data-fragment]");
  if (!fragments().length) return;
  const source = new EventSource("/api/events");
  let poll = null;
  const onEvent = (msg) => {
    const ev = JSON.parse(msg.data);
    for (const el of fragments()) if (matches(el, ev)) schedule(el);
  };
  for (const type of ["job", "task", "worker", "project"]) source.addEventListener(type, onEvent);
  source.addEventListener("notice", (msg) => {
    const ev = JSON.parse(msg.data);
    showNotice(ev);
    for (const el of fragments()) if (matches(el, ev)) schedule(el);
  });
  source.onopen = () => {
    if (live) live.hidden = true;
    clearInterval(poll); poll = null;
    for (const el of fragments()) schedule(el, 0); // catch up on anything missed
  };
  source.onerror = () => {
    if (live) live.hidden = false;
    if (!poll) poll = setInterval(() => fragments().forEach((el) => schedule(el, 0)), 10000);
  };
}

// ------------------------------------------------------------------ actions
async function call(method, url, body) {
  const resp = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (resp.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname); throw new Error("not logged in"); }
  if (!resp.ok) {
    let detail = resp.statusText;
    try { const data = await resp.json(); detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail); } catch {}
    throw new Error(detail);
  }
  return resp.status === 204 ? null : resp.json();
}

function refreshAll() { document.querySelectorAll("[data-fragment]").forEach((el) => schedule(el, 0)); }

document.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-post], [data-patch], [data-delete], [data-log], [data-close-dialog]");
  if (!btn) return;
  if (btn.dataset.closeDialog !== undefined) { btn.closest("dialog").close(); return; }
  if (btn.dataset.log) { showLog(btn.dataset.log, btn.dataset.logTitle); return; }
  if (btn.dataset.confirm && !confirm(btn.dataset.confirm)) return;
  btn.disabled = true;
  try {
    if (btn.dataset.post) await call("POST", btn.dataset.post);
    else if (btn.dataset.patch) await call("PATCH", btn.dataset.patch, JSON.parse(btn.dataset.body || "{}"));
    else if (btn.dataset.delete) { await call("DELETE", btn.dataset.delete); location.href = btn.dataset.redirect || "/"; return; }
    refreshAll();
  } catch (err) {
    alert(err.message);
  } finally {
    btn.disabled = false;
  }
});

async function showLog(url, title) {
  const dialog = document.getElementById("log-dialog");
  const body = document.getElementById("log-body");
  document.getElementById("log-title").textContent = title ? `Log for frames ${title.replace(/^Frames /, "")}` : "Task log";
  body.textContent = "Loading.";
  dialog.showModal();
  try {
    const resp = await fetch(url);
    body.textContent = (await resp.text()) || "This chunk has not written a log yet.";
    body.scrollTop = body.scrollHeight;
  } catch (err) {
    body.textContent = `Could not load the log: ${err.message}`;
  }
}

// ------------------------------------------------------------------ job queue
// Apply an update that was held back while a menu was open or a job was dragged.
function catchUp(node) {
  const el = node.closest("[data-fragment]");
  if (el?._stale) { el._stale = false; schedule(el, 0); }
}

async function updateJob(node, url, body) {
  const el = node.closest("[data-fragment]");
  try {
    await call("PATCH", url, body);
  } catch (err) {
    alert(err.message);
  }
  el._last = null; // the page already shows the change: redraw even if the farm's list did not change
  schedule(el, 0);
}

for (const type of ["pointerdown", "keydown"]) {
  document.addEventListener(type, (e) => {
    const select = e.target.closest?.("select[data-priority]");
    if (!select) return;
    if (type === "pointerdown" || [" ", "Enter", "F4"].includes(e.key) || (e.altKey && e.key.startsWith("Arrow"))) select.dataset.open = "";
    else if (e.key === "Escape") { delete select.dataset.open; catchUp(select); }
  });
}
document.addEventListener("focusout", (e) => {
  if (e.target.dataset?.open === undefined) return;
  delete e.target.dataset.open;
  catchUp(e.target);
});
document.addEventListener("change", (e) => {
  const select = e.target.closest("select[data-priority]");
  if (!select) return;
  delete select.dataset.open;
  updateJob(select, select.dataset.priority, { priority: Number(select.value) });
});

// Move a row to a gap in the queue: gap 0 is the top, gap n is below the nth row.
function moveRow(row, gap) {
  const rows = [...row.parentElement.children];
  const from = rows.indexOf(row);
  if (gap < 0 || gap > rows.length || gap === from || gap === from + 1) return false;
  // Name the neighbour on the side it came to, so its priority changes no more than it must.
  const up = gap < from;
  const neighbour = up ? rows[gap] : rows[gap - 1];
  neighbour[up ? "before" : "after"](row);
  updateJob(row, `/api/jobs/${row.dataset.jobRow}`, { [up ? "before" : "after"]: neighbour.dataset.jobRow });
  return true;
}

document.addEventListener("keydown", (e) => {
  const grip = e.target.closest?.(".grip");
  if (!grip || !["ArrowUp", "ArrowDown"].includes(e.key)) return;
  e.preventDefault();
  const row = grip.closest(".job-row");
  const from = [...row.parentElement.children].indexOf(row);
  if (moveRow(row, e.key === "ArrowUp" ? from - 1 : from + 2)) grip.focus();
});

document.addEventListener("pointerdown", (e) => {
  const grip = e.target.closest(".grip");
  if (!grip || e.button !== 0) return;
  const row = grip.closest(".job-row");
  const rows = [...row.parentElement.children];
  let gap = null;
  const clear = () => rows.forEach((r) => r.classList.remove("drop-before", "drop-after"));
  const onMove = (ev) => {
    if (ev.clientY < 60) scrollBy(0, -15);
    else if (ev.clientY > innerHeight - 60) scrollBy(0, 15);
    gap = rows.filter((r) => { const box = r.getBoundingClientRect(); return ev.clientY > box.top + box.height / 2; }).length;
    clear();
    if (gap < rows.length) rows[gap].classList.add("drop-before");
    else rows[gap - 1].classList.add("drop-after");
  };
  const stop = (drop) => {
    grip.removeEventListener("pointermove", onMove);
    grip.removeEventListener("pointerup", onUp);
    grip.removeEventListener("pointercancel", onCancel);
    document.removeEventListener("keydown", onKey);
    clear();
    row.classList.remove("dragging");
    if (drop && gap !== null) moveRow(row, gap);
    catchUp(row);
  };
  const onUp = () => stop(true);
  const onCancel = () => stop(false);
  const onKey = (ev) => { if (ev.key === "Escape") stop(false); };
  grip.setPointerCapture(e.pointerId);
  row.classList.add("dragging");
  grip.addEventListener("pointermove", onMove);
  grip.addEventListener("pointerup", onUp);
  grip.addEventListener("pointercancel", onCancel);
  document.addEventListener("keydown", onKey);
});

// ------------------------------------------------------------------ upload
function setupUpload() {
  const zone = document.getElementById("dropzone");
  if (!zone) return;
  const input = document.getElementById("file-input");
  const errorBox = document.getElementById("upload-error");
  let currentFile = null;

  const showError = (msg) => { errorBox.textContent = msg; errorBox.hidden = !msg; };
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault(); zone.classList.remove("over");
    if (e.dataTransfer.files.length) start(e.dataTransfer.files[0]);
  });
  input.addEventListener("change", () => { if (input.files.length) start(input.files[0]); });
  document.getElementById("main-blend-go").addEventListener("click", () => finish(document.getElementById("main-blend").value));

  let uploadId = null;

  async function start(file) {
    showError("");
    document.getElementById("main-blend-choice").hidden = true;
    if (!/\.(blend|zip)$/i.test(file.name)) { showError("Choose a .blend file or a .zip of the project folder."); return; }
    currentFile = file;
    const bar = document.getElementById("upload-bar");
    const pct = document.getElementById("upload-pct");
    document.getElementById("upload-name").textContent = file.name;
    document.getElementById("upload-progress").hidden = false;
    try {
      const info = await call("POST", "/api/uploads", { filename: file.name, size: file.size });
      uploadId = info.id;
      for (let n = 0; n < info.chunk_count; n++) {
        const blob = file.slice(n * info.chunk_size, Math.min((n + 1) * info.chunk_size, file.size));
        for (let attempt = 1; ; attempt++) {
          try {
            const resp = await fetch(`/api/uploads/${info.id}/chunks/${n}`, { method: "PUT", body: blob, headers: { "Content-Type": "application/octet-stream" } });
            if (!resp.ok) throw new Error(`chunk ${n}: ${resp.status}`);
            break;
          } catch (err) {
            if (attempt >= CHUNK_RETRIES) throw err;
            await new Promise((r) => setTimeout(r, 1000 * attempt));
          }
        }
        const done = Math.min((n + 1) * info.chunk_size, file.size) / file.size;
        bar.value = done;
        pct.textContent = `${Math.round(done * 100)}%`;
      }
      pct.textContent = "Checking file.";
      await finish(null);
    } catch (err) {
      showError(`Upload failed: ${err.message}`);
    }
  }

  async function finish(mainBlend) {
    try {
      const project = await call("POST", `/api/uploads/${uploadId}/complete`, { main_blend: mainBlend });
      location.href = `/projects/${project.id}`;
    } catch (err) {
      const choices = err.message.match(/choose main_blend from \[(.*)\]/);
      if (choices) {
        const select = document.getElementById("main-blend");
        select.innerHTML = "";
        for (const name of choices[1].split(/',\s*'/).map((s) => s.replace(/^'|'$/g, ""))) {
          const opt = document.createElement("option");
          opt.value = opt.textContent = name;
          select.append(opt);
        }
        document.getElementById("main-blend-choice").hidden = false;
        document.getElementById("upload-pct").textContent = "";
      } else {
        showError(`${currentFile ? currentFile.name + ": " : ""}${err.message}`);
      }
    }
  }
}

// ------------------------------------------------------------------ submit a job
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("#submit-form");
  if (!form) return;
  e.preventDefault();
  const data = new FormData(form);
  const job = { project_id: form.dataset.project, allow_scripts: data.get("allow_scripts") === "on" };
  const tiled = data.get("mode") === "tiled";
  for (const key of ["name", "worker_os", "cycles_device", "engine", "output_format"]) if (data.get(key)) job[key] = data.get(key);
  const scenes = data.getAll("scenes");
  if (form.querySelector("#scene-choice")) job.scenes = scenes;
  const ownRanges = !tiled && scenes.length > 1 && data.get("same_range") !== "on";
  const numbers = tiled ? ["priority", "frame", "samples", "resolution_pct"]
                        : ["priority", "frame_start", "frame_end", "frame_step", "chunk_size", "samples", "resolution_pct"];
  for (const key of numbers) {
    if (ownRanges && (key === "frame_start" || key === "frame_end")) continue;
    if (data.get(key) !== null && data.get(key) !== "") job[key] = Number(data.get(key));
  }
  if (tiled) job.tiles = data.get("tiles");
  if (!tiled && data.get("make_video") === "on") job.make_video = true;
  const image = {};
  for (const key of ["color_depth", "color_mode", "exr_codec"]) {
    const el = form.elements[key];
    if (el && !el.closest(".fmt-opt").hidden && el.value) image[key] = el.value;
  }
  for (const key of ["quality", "compression"]) {
    const el = form.elements[key];
    if (el && !el.closest(".fmt-opt").hidden && el.value !== "") image[key] = Number(el.value);
  }
  if (Object.keys(image).length) job.image = image;
  if (form.elements.copy_frames) {
    job.copy_frames = form.elements.copy_frames.checked;
    if (job.copy_frames && data.get("copy_subfolder")) job.copy_subfolder = data.get("copy_subfolder");
  }
  const errorBox = document.getElementById("submit-error");
  const button = form.querySelector("button[type=submit]");
  if (form.querySelector("#scene-choice") && !scenes.length) {
    errorBox.textContent = "Choose at least one scene.";
    errorBox.hidden = false;
    return;
  }
  button.disabled = true;
  try {
    const created = await call("POST", "/api/jobs", job);
    location.href = `/jobs/${created.id}`;
  } catch (err) {
    errorBox.textContent = err.message;
    errorBox.hidden = false;
    button.disabled = false;
  }
});

// Render form: show only the settings that apply to the chosen format, scenes and copy option.
function updateSubmitForm(form) {
  const fmt = form.elements.output_format?.value;
  form.querySelectorAll(".fmt-opt").forEach((box) => {
    box.hidden = !box.dataset.formats.split(" ").includes(fmt);
    const select = box.querySelector("select");
    if (!select) return;
    for (const opt of select.options) {
      opt.hidden = Boolean(opt.dataset.formats) && !opt.dataset.formats.split(" ").includes(fmt);
    }
    if (select.selectedOptions[0]?.hidden) select.value = "";
  });
  const ticked = [...form.querySelectorAll("input[name=scenes]:checked")];
  const several = ticked.length > 1;
  form.querySelectorAll(".multi-scene-only").forEach((el) => { el.hidden = !several || form.elements.mode.value === "tiled"; });
  const same = form.elements.same_range?.checked;
  for (const name of ["frame_start", "frame_end"]) {
    const input = form.elements[name];
    input.disabled = several && !same;
    input.closest(".range-field").hidden = several && !same;
    if (ticked.length === 1 && !input.dataset.touched) input.value = ticked[0].dataset[name === "frame_start" ? "start" : "end"];
  }
  if (ticked.length === 1 && form.elements.frame && !form.elements.frame.dataset.touched) form.elements.frame.value = ticked[0].dataset.current;
  const copy = form.elements.copy_frames;
  form.querySelectorAll(".copy-opt").forEach((el) => { el.hidden = !copy?.checked; });
}
document.addEventListener("change", (e) => {
  const form = e.target.closest("#submit-form");
  if (!form) return;
  if (["frame_start", "frame_end", "frame"].includes(e.target.name)) e.target.dataset.touched = "1";
  updateSubmitForm(form);
});
document.addEventListener("click", (e) => {
  if (e.target.id !== "all-scenes") return;
  const form = e.target.closest("form");
  form.querySelectorAll("input[name=scenes]:not(:disabled)").forEach((box) => { box.checked = true; });
  updateSubmitForm(form);
});
// The form arrives in a fragment once inspection finishes; set it up whenever it appears.
new MutationObserver(() => {
  const form = document.getElementById("submit-form");
  if (form && !form.dataset.ready) { form.dataset.ready = "1"; updateSubmitForm(form); }
}).observe(document.documentElement, { childList: true, subtree: true });

// ------------------------------------------------------------------ desktop notifications
const NOTIFY_KEY = "blendstead.notify";
const NOTIFY_EVENTS = ["job.done", "job.failed", "task.failed", "worker.offline"];

function notifyWanted() { return localStorage.getItem(NOTIFY_KEY) === "on" && "Notification" in window && Notification.permission === "granted"; }

function showNotice(ev) {
  if (!notifyWanted() || !NOTIFY_EVENTS.includes(ev.event)) return;
  const n = new Notification(ev.title || "BlendStead", { body: ev.message || "", tag: `${ev.event}:${ev.id}` });
  n.onclick = () => { window.focus(); if (ev.job_id) location.href = `/jobs/${ev.job_id}`; else location.href = "/workers"; };
}

function setupNotifyToggle() {
  const btn = document.getElementById("notify-toggle");
  if (!btn || !("Notification" in window)) return;
  const label = () => { btn.textContent = notifyWanted() ? "Notifications on" : "Notify me"; btn.setAttribute("aria-pressed", String(notifyWanted())); };
  btn.hidden = false;
  label();
  btn.addEventListener("click", async () => {
    if (notifyWanted()) { localStorage.setItem(NOTIFY_KEY, "off"); label(); return; }
    const permission = Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
    if (permission === "granted") localStorage.setItem(NOTIFY_KEY, "on");
    else alert("The browser blocked notifications for this site. Allow them in the site settings to use this.");
    label();
  });
}

// ------------------------------------------------------------------ webhook form
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("#webhook-form");
  if (!form) return;
  e.preventDefault();
  const data = new FormData(form);
  const body = { name: data.get("name"), url: data.get("url"), kind: data.get("kind"), events: data.getAll("events") };
  if (data.get("secret")) body.secret = data.get("secret");
  const errorBox = document.getElementById("webhook-error");
  try {
    await call("POST", "/api/webhooks", body);
    form.reset();
    errorBox.hidden = true;
    refreshAll();
  } catch (err) {
    errorBox.textContent = err.message;
    errorBox.hidden = false;
  }
});
document.addEventListener("change", (e) => {
  if (e.target.id !== "w-kind") return;
  e.target.form.querySelectorAll(".json-only").forEach((el) => { el.hidden = e.target.value !== "json"; });
});

// Show the fields for the chosen render mode.
document.addEventListener("change", (e) => {
  if (e.target.name !== "mode") return;
  const form = e.target.closest("form");
  const tiled = e.target.value === "tiled";
  form.querySelectorAll(".mode-tiled").forEach((el) => { el.hidden = !tiled; });
  form.querySelectorAll(".mode-animation").forEach((el) => { el.hidden = tiled; });
});

function fmtSize(n) {
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (n < 1024 || unit === "GB") return unit === "B" ? `${n} B` : `${n.toFixed(1)} ${unit}`;
    n /= 1024;
  }
}

// Copy folder (NAS).
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("#copy-form");
  if (!form) return;
  e.preventDefault();
  const errorBox = document.getElementById("copy-error");
  const saved = document.getElementById("copy-saved");
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  saved.hidden = true;
  try {
    const value = await call("PUT", "/api/storage/copy", {
      folder: form.elements.folder.value.trim() || null, by_default: form.elements.by_default.checked });
    form.elements.folder.value = value.folder || "";
    form.elements.by_default.checked = value.by_default;
    errorBox.hidden = true;
    saved.hidden = false;
  } catch (err) {
    errorBox.textContent = err.message;
    errorBox.hidden = false;
  } finally {
    button.disabled = false;
  }
});

// Storage rules: empty boxes mean "no limit".
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("#storage-form");
  if (!form) return;
  e.preventDefault();
  const body = {};
  for (const name of ["retention_days", "max_storage_gb", "blender_cache_gb"]) {
    const value = parseFloat(form.elements[name].value);
    body[name] = value > 0 ? value : null;
  }
  const errorBox = document.getElementById("storage-error");
  try {
    await call("PUT", "/api/storage/policy", body);
    errorBox.hidden = true;
    refreshAll();
  } catch (err) {
    errorBox.textContent = err.message;
    errorBox.hidden = false;
  }
});
document.addEventListener("click", async (e) => {
  if (e.target.id !== "cleanup-preview") return;
  const box = document.getElementById("cleanup-result");
  e.target.disabled = true;
  try {
    const r = await call("POST", "/api/storage/cleanup?dry_run=true");
    const items = [...r.jobs.map((j) => "Job " + j), ...r.projects.map((p) => "Project " + p),
                   ...r.blender_builds.map((b) => "Blender build " + b)];
    if (r.uploads) items.push(r.uploads + " unfinished upload(s)");
    box.replaceChildren();
    const head = document.createElement("p");
    head.textContent = items.length
      ? `The saved rules would remove ${items.length} item(s), freeing ${fmtSize(r.freed_bytes)}:`
      : "The saved rules would remove nothing right now.";
    box.append(head);
    if (items.length) {
      const list = document.createElement("ul");
      for (const text of items.slice(0, 50)) { const li = document.createElement("li"); li.textContent = text; list.append(li); }
      box.append(list);
    }
    box.hidden = false;
  } catch (err) {
    alert(err.message);
  } finally {
    e.target.disabled = false;
  }
});

// ------------------------------------------------------------------ daily turn-off
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-off-schedule]");
  if (btn) {
    const form = document.getElementById("off-form");
    form.dataset.url = btn.dataset.offSchedule;
    form.elements.off_at.value = btn.dataset.offAt;
    form.elements.off_stop_now.checked = btn.dataset.stopNow === "yes";
    document.getElementById("off-title").textContent = `Daily turn-off for ${btn.dataset.name}`;
    document.getElementById("off-remove").hidden = !btn.dataset.offAt;
    document.getElementById("off-error").hidden = true;
    document.getElementById("off-dialog").showModal();
  } else if (e.target.id === "off-remove") {
    saveOffSchedule({ off_at: "" });
  }
});
document.addEventListener("submit", (e) => {
  if (e.target.id !== "off-form") return;
  e.preventDefault();
  const { off_at, off_stop_now } = e.target.elements;
  saveOffSchedule({ off_at: off_at.value.slice(0, 5), off_stop_now: off_stop_now.checked });
});
async function saveOffSchedule(body) {
  const errorBox = document.getElementById("off-error");
  try {
    await call("PATCH", document.getElementById("off-form").dataset.url, body);
    document.getElementById("off-dialog").close();
    refreshAll();
  } catch (err) {
    errorBox.textContent = err.message;
    errorBox.hidden = false;
  }
}

document.addEventListener("DOMContentLoaded", () => { connect(); setupUpload(); setupNotifyToggle(); });
