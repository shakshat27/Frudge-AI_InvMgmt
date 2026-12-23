// Frudge UI. All text goes in with textContent: nothing from the model or the
// server is ever parsed as HTML.

const $ = (id) => document.getElementById(id);
const shots = []; // Blobs waiting to be scanned
let stream = null;
let scanning = false;

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children) node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return node;
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof body.detail === "string" ? body.detail : `Request failed (${res.status})`);
  return body;
}

// Round down: never show more time than there is.
const fmtDays = (d) => {
  const n = Math.floor(d);
  return d <= 0 ? "expired" : d < 0.5 ? "a few hours" : n < 1 ? "less than a day" : `${n} day${n === 1 ? "" : "s"}`;
};

// ------------------------------------------------------------------ status

async function loadStatus() {
  const badge = $("provider");
  const problem = $("providerProblem");
  try {
    const s = await api("/api/status");
    if (s.provider === "fake") {
      badge.textContent = "Offline demo provider: reads demo images only";
      badge.className = "badge warn";
    } else {
      badge.textContent = `Ollama · ${s.model} · ${s.ready ? `ready at ${s.host}` : s.reachable ? "not usable" : "not reachable"}`;
      badge.className = `badge ${s.ready ? "ok" : "bad"}`;
    }
    problem.textContent = s.problem ?? "";
    problem.hidden = !s.problem;
  } catch (e) {
    badge.textContent = "Frudge server not reachable";
    badge.className = "badge bad";
  }
}

// ------------------------------------------------------------------ capture

function renderShots() {
  const box = $("shots");
  box.replaceChildren(
    ...shots.map((blob, i) => {
      const url = URL.createObjectURL(blob);
      return el("figure", {}, el("img", { src: url, alt: `photo ${i + 1}`, onload: () => URL.revokeObjectURL(url) }),
        el("button", { class: "x", title: "Remove", "aria-label": `Remove photo ${i + 1}`, ...(scanning ? { disabled: "" } : {}), onclick: () => { shots.splice(i, 1); renderShots(); } }, "×"));
    })
  );
  // The set of photos is fixed while a scan runs.
  $("scanBtn").disabled = $("clearBtn").disabled = scanning || shots.length === 0;
  $("snapBtn").disabled = $("fileInput").disabled = scanning || shots.length >= 3;
}

$("cameraBtn").addEventListener("click", async () => {
  if (stream) {
    stream.getTracks().forEach((t) => t.stop());
    stream = null;
    $("video").hidden = $("cameraRow").hidden = true;
    $("cameraBtn").textContent = "Start camera";
    return;
  }
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
    $("video").srcObject = stream;
    $("video").hidden = $("cameraRow").hidden = false;
    $("cameraBtn").textContent = "Stop camera";
  } catch (e) {
    $("scanStatus").textContent = `Camera unavailable: ${e.message}`;
  }
});

$("snapBtn").addEventListener("click", () => {
  const v = $("video");
  const c = document.createElement("canvas");
  c.width = v.videoWidth;
  c.height = v.videoHeight;
  c.getContext("2d").drawImage(v, 0, 0);
  c.toBlob((b) => { if (b && !scanning && shots.length < 3) { shots.push(b); renderShots(); } }, "image/jpeg", 0.9);
});

$("fileInput").addEventListener("change", (e) => {
  const picked = [...e.target.files];
  const extra = picked.splice(3 - shots.length).length;
  shots.push(...picked);
  if (extra) $("scanStatus").textContent = `Up to 3 photos per scan; ${extra} left out.`;
  e.target.value = "";
  renderShots();
});

$("clearBtn").addEventListener("click", () => { shots.length = 0; renderShots(); });

$("scanBtn").addEventListener("click", async () => {
  const form = new FormData();
  shots.forEach((b, i) => form.append("files", b, `photo${i + 1}.jpg`));
  form.append("location", $("location").value);
  scanning = true;
  renderShots();
  // A local model can take minutes, so show that something is happening.
  const started = Date.now();
  const tick = () => { $("scanStatus").textContent = `Scanning… ${Math.round((Date.now() - started) / 1000)} s`; };
  tick();
  const timer = setInterval(tick, 1000);
  try {
    const r = await api("/api/scans", { method: "POST", body: form });
    clearInterval(timer);
    const names = new Set(r.detections.map((d) => d.name)).size;
    $("scanStatus").textContent = r.note ?? `Saw ${names} kind${names === 1 ? "" : "s"} of food.`;
    $("scanEvents").replaceChildren(
      ...(r.events.length ? r.events.map(eventLine) : [el("li", { class: "muted" }, "No changes to the inventory.")])
    );
    shots.length = 0;
    await refresh();
  } catch (e) {
    clearInterval(timer);
    $("scanStatus").textContent = `${e.message} The photos are still here to try again.`;
    loadStatus();
  } finally {
    scanning = false;
    renderShots();
  }
});

// ------------------------------------------------------------------ inventory

function freshnessBadge(item) {
  const cls = { fresh: "ok", "use soon": "warn", expired: "bad" }[item.freshness];
  const text = item.freshness === "expired" ? "expired" : item.freshness === "fresh" ? `${fmtDays(item.days_left)} left` : `use soon · ${fmtDays(item.days_left)}`;
  return el("span", { class: `badge ${cls}` }, text);
}

async function patchItem(id, body) {
  try {
    await api(`/api/items/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch (e) {
    alert(e.message);
  }
  await refresh(); // also after an error, to put the real value back
}

function inventoryRow(item) {
  const qty = el("input", { type: "number", min: "0", max: "500", step: "0.5", value: String(item.quantity), class: "num", "aria-label": `${item.key} quantity` });
  qty.addEventListener("change", () => patchItem(item.id, { quantity: Number(qty.value) }));
  const name = el("td", {}, item.key);
  if (item.status === "pending") name.append(el("span", { class: "muted small" }, " (unconfirmed)"));
  else if (item.misses > 0) name.append(el("span", { class: "muted small", title: "If it's finished, press used up" }, " (not seen in the last scan)"));
  if (!item.known_food) name.append(el("span", { class: "muted small", title: "Not in the food table, so a short life is assumed. Use set days to correct it." }, " ?"));
  return el("tr", {},
    name,
    el("td", { class: "muted" }, item.location),
    el("td", { class: "r" }, qty),
    el("td", {}, freshnessBadge(item)),
    el("td", { class: "muted" }, item.stage === "unknown" ? "" : item.stage),
    el("td", { class: "r" },
      el("button", { class: "link", onclick: () => {
        const d = prompt(`Days until ${item.key} goes off?`, String(Math.max(0, Math.floor(item.days_left))));
        if (d !== null && d.trim() !== "") patchItem(item.id, { days_left: Number(d) });
      } }, "set days"),
      " ",
      el("button", { class: "link", title: "This is a newly bought one: start its date again", onclick: () => patchItem(item.id, { new_pack: true }) }, "new one"),
      " ",
      el("button", { class: "link", onclick: () => patchItem(item.id, { status: "gone" }) }, "used up"))
  );
}

$("addForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    await api("/api/items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: f.get("name"), quantity: Number(f.get("quantity")), location: f.get("location") }),
    });
    e.target.reset();
    await refresh();
  } catch (err) {
    alert(err.message);
  }
});

// ------------------------------------------------------------------ panels

function eventLine(ev) {
  const verb = { added: "+", removed: "−", quantity: "≈", stage: "↘", manual: "✎" }[ev.kind] ?? "·";
  const when = ev.at ? new Date(ev.at).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }) + " · " : "";
  return el("li", {}, el("span", { class: `ev ${ev.kind}` }, verb), ` ${when}${ev.key} (${ev.location}): ${ev.detail}`);
}

async function refresh() {
  const [inv, rec, shop, par, evs] = await Promise.all([
    api("/api/inventory"), api("/api/recipes"), api("/api/shopping"), api("/api/par"), api("/api/events?limit=30"),
  ]);
  $("invBody").replaceChildren(...inv.items.map(inventoryRow));
  $("invEmpty").hidden = inv.items.length > 0;

  $("soonList").replaceChildren(
    ...(inv.use_soon.length
      ? inv.use_soon.map((i) => el("li", {}, el("strong", {}, `${i.key} ×${i.quantity}`), " ", freshnessBadge(i)))
      : [el("li", { class: "muted" }, "Nothing about to go off.")])
  );

  $("recipeList").replaceChildren(
    ...(rec.recipes.length
      ? rec.recipes.map((r) =>
          el("li", {},
            el("div", { class: "row between" }, el("strong", {}, r.name), el("span", { class: "muted small" }, `${r.minutes} min`)),
            el("div", { class: "small" }, "Uses: ", r.uses.join(", "),
              r.uses_soon.length ? el("span", { class: "badge warn" }, `saves ${r.uses_soon.join(", ")}`) : ""),
            r.missing.length ? el("div", { class: "small bad-text" }, `Missing: ${r.missing.join(", ")}`) : "",
            el("div", { class: "muted small" }, r.steps)))
      : [el("li", { class: "muted" }, "Scan something first.")])
  );

  $("shopList").replaceChildren(
    ...(shop.items.length
      ? shop.items.map((s) =>
          el("li", { class: "row between" },
            el("span", {}, el("strong", {}, s.key), ` buy ${s.buy} (${s.reason}; have ${s.have}, usual ${s.par})`),
            s.url ? el("a", { href: s.url, target: "_blank", rel: "noopener noreferrer", class: "link" }, "search") : ""))
      : [el("li", { class: "muted" }, Object.keys(par.levels).length ? "All stocked up." : "Set your usual stock below.")])
  );
  if (document.activeElement !== $("parText")) {
    $("parText").value = Object.entries(par.levels).map(([k, v]) => `${k} ${v}`).join("\n");
  }

  $("eventList").replaceChildren(...(evs.events.length ? evs.events.map(eventLine) : [el("li", { class: "muted" }, "No activity yet.")]));
}

$("parSave").addEventListener("click", async () => {
  const levels = {};
  for (const line of $("parText").value.split("\n")) {
    if (!line.trim()) continue;
    const m = line.trim().match(/^(.+?)\s+(\d+(?:\.\d+)?)$/);
    // Saving replaces the whole list, so a skipped line would be a deleted one.
    if (!m) return alert(`Can't read "${line.trim()}". Write a name and a number, like "milk 1".`);
    if (m[1] in levels) return alert(`${m[1]} is listed twice.`);
    levels[m[1]] = Number(m[2]);
  }
  try {
    await api("/api/par", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ levels }) });
    await refresh();
  } catch (e) {
    alert(e.message);
  }
});

loadStatus();
setInterval(() => { if (!document.hidden && !scanning) loadStatus(); }, 30000);
refresh().catch((e) => { $("scanStatus").textContent = e.message; });
renderShots();
