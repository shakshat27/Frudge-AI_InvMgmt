// Frudge UI. All text goes in with textContent: nothing from the model or the
// server is ever parsed as HTML.

const $ = (id) => document.getElementById(id);
const shots = []; // Blobs waiting to be scanned
let stream = null;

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

const fmtDays = (d) => (d <= 0 ? "expired" : d < 1 ? "today" : `${Math.round(d)} day${Math.round(d) === 1 ? "" : "s"}`);

// ------------------------------------------------------------------ status

async function loadStatus() {
  const s = await api("/api/status");
  const badge = $("provider");
  if (s.error) {
    badge.textContent = `Provider error: ${s.error}`;
    badge.className = "badge bad";
  } else if (s.provider === "fake") {
    badge.textContent = "Offline demo provider: reads demo images only, no AI calls";
    badge.className = "badge warn";
  } else {
    badge.textContent = `Gemini · ${s.model} · each scan is one API call`;
    badge.className = "badge ok";
  }
}

// ------------------------------------------------------------------ capture

function renderShots() {
  const box = $("shots");
  box.replaceChildren(
    ...shots.map((blob, i) => {
      const url = URL.createObjectURL(blob);
      return el("figure", {}, el("img", { src: url, alt: `photo ${i + 1}` }),
        el("button", { class: "x", title: "Remove", onclick: () => { shots.splice(i, 1); renderShots(); } }, "×"));
    })
  );
  $("scanBtn").disabled = shots.length === 0;
  $("clearBtn").disabled = shots.length === 0;
  $("snapBtn").disabled = shots.length >= 3;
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
  c.toBlob((b) => { if (b && shots.length < 3) { shots.push(b); renderShots(); } }, "image/jpeg", 0.9);
});

$("fileInput").addEventListener("change", (e) => {
  for (const f of e.target.files) if (shots.length < 3) shots.push(f);
  e.target.value = "";
  renderShots();
});

$("clearBtn").addEventListener("click", () => { shots.length = 0; renderShots(); });

$("scanBtn").addEventListener("click", async () => {
  const form = new FormData();
  shots.forEach((b, i) => form.append("files", b, `photo${i + 1}.jpg`));
  form.append("location", $("location").value);
  $("scanBtn").disabled = true;
  $("scanStatus").textContent = "Scanning…";
  try {
    const r = await api("/api/scans", { method: "POST", body: form });
    $("scanStatus").textContent = `Saw ${r.detections.length} item type${r.detections.length === 1 ? "" : "s"}.`;
    $("scanEvents").replaceChildren(
      ...(r.events.length ? r.events.map(eventLine) : [el("li", { class: "muted" }, "No changes to the inventory.")])
    );
    shots.length = 0;
    renderShots();
    await refresh();
  } catch (e) {
    $("scanStatus").textContent = e.message;
    $("scanBtn").disabled = false;
  }
});

// ------------------------------------------------------------------ inventory

function freshnessBadge(item) {
  const cls = { fresh: "ok", "use soon": "warn", expired: "bad" }[item.freshness];
  const text = item.freshness === "expired" ? "expired" : item.freshness === "fresh" ? `${fmtDays(item.days_left)} left` : `use soon · ${fmtDays(item.days_left)}`;
  return el("span", { class: `badge ${cls}` }, text);
}

async function patchItem(id, body) {
  await api(`/api/items/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  await refresh();
}

function inventoryRow(item) {
  const qty = el("input", { type: "number", min: "0", max: "500", step: "0.5", value: String(item.quantity), class: "num", "aria-label": `${item.key} quantity` });
  qty.addEventListener("change", () => patchItem(item.id, { quantity: Number(qty.value) }).catch(alert));
  const name = el("td", {}, item.key);
  if (item.status === "pending") name.append(el("span", { class: "muted small" }, " (unconfirmed)"));
  if (!item.known_food) name.append(el("span", { class: "muted small", title: "Not in the food table; default shelf life used" }, " ?"));
  return el("tr", {},
    name,
    el("td", { class: "muted" }, item.location),
    el("td", { class: "r" }, qty),
    el("td", {}, freshnessBadge(item)),
    el("td", { class: "muted" }, item.stage === "unknown" ? "" : item.stage),
    el("td", { class: "r" },
      el("button", { class: "link", onclick: () => {
        const d = prompt(`Days until ${item.key} goes off?`, String(Math.max(0, Math.round(item.days_left))));
        if (d !== null && d.trim() !== "") patchItem(item.id, { days_left: Number(d) }).catch(alert);
      } }, "set days"),
      " ",
      el("button", { class: "link", onclick: () => patchItem(item.id, { status: "gone" }).catch(alert) }, "used up"))
  );
}

$("addForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    await api("/api/items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: f.get("name"), quantity: Number(f.get("quantity")), location: $("location").value }),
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
    const m = line.trim().match(/^(.+?)\s+(\d+(?:\.\d+)?)$/);
    if (m) levels[m[1]] = Number(m[2]);
  }
  try {
    await api("/api/par", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ levels }) });
    await refresh();
  } catch (e) {
    alert(e.message);
  }
});

loadStatus();
refresh();
renderShots();
