const $ = (id) => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
// Drawing positions only. Distances come from the simulator.
const AT = {
  "fridge top": [70, 60], "fridge door": [70, 125], "fridge drawer": [70, 190], "upper cupboard": [210, 60], "counter": [210, 125],
  "sink": [350, 125], "lower cupboard": [350, 60], "stove": [490, 125], "pantry": [630, 320], "table": [350, 460], "island": [350, 290], "fruit bowl": [150, 400],
};
const HOME = [440, 215];
let S, item = "milk", hiding = false, busy = false;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function api(path, body) {
  const res = await fetch(`/api/robot${path}`, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Error ${res.status}`);
  return data;
}
function svg(tag, attrs, parent, text) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  parent?.append(e);
  return e;
}
const P = {};
let bot;
function build() {
  for (const [name, [x, y]] of Object.entries(AT)) {
    const g = svg("g", { class: "place", transform: `translate(${x - 62},${y - 27})` }, $("map"));
    svg("rect", { width: 124, height: 54, rx: 8 }, g);
    const fill = svg("rect", { width: 124, height: 54, rx: 8, class: "fill" }, g);
    svg("rect", { width: 124, height: 54, rx: 8, class: "edge", style: "fill:none" }, g);
    svg("text", { x: 62, y: 24 }, g, name);
    const pct = svg("text", { x: 62, y: 42, class: "pct" }, g);
    const mark = svg("text", { x: 112, y: 16, style: "font-size:16px;fill:var(--amber)" }, g);
    const act = () => hiding && hideAt(name);
    g.addEventListener("click", act);
    g.addEventListener("keydown", (e) => (e.key === "Enter" || e.key === " ") && act());
    P[name] = { g, fill, pct, mark };
  }
  bot = svg("g", { id: "bot" }, $("map"));
  svg("circle", { r: 17, fill: "var(--ink)" }, bot);
  svg("circle", { r: 4, cx: -6, cy: -3, fill: "#fff" }, bot);
  svg("circle", { r: 4, cx: 6, cy: -3, fill: "#fff" }, bot);
  go(HOME);
}
function go([x, y]) { bot.style.transform = `translate(${x}px,${y}px)`; }
function paint(belief) {
  for (const [n, p] of Object.entries(P)) {
    const v = belief[n];
    p.fill.style.opacity = 0.75 * Math.sqrt(v);
    p.pct.textContent = v >= 0.005 ? `${Math.round(v * 100)}%` : "";
    p.mark.textContent = $("truth").checked && S.items[item].truth === n ? "★" : "";
  }
}
function render() {
  const it = S.items[item];
  $("clock").textContent = `Day ${Math.floor(S.hour / 24) + 1}, hour ${Math.floor(S.hour % 24)}`;
  $("mapTitle").textContent = `Where the robot thinks the ${item} is`;
  for (const b of $("items").children) b.setAttribute("aria-pressed", b.textContent === item);
  for (const id of ["fetch", "hide", "wait", "cook"]) $(id).disabled = busy;
  for (const p of Object.values(P)) { p.g.classList.toggle("pick", hiding); hiding ? p.g.setAttribute("tabindex", 0) : p.g.removeAttribute("tabindex"); }
  $("hide").textContent = hiding ? "Cancel" : "Hide it somewhere";
  paint(it.belief);
}
function say(...nodes) { $("result").replaceChildren(...nodes); }
function p(text, cls = "") { const e = document.createElement("p"); e.textContent = text; e.className = cls; return e; }
function clear() { for (const q of Object.values(P)) q.g.classList.remove("looking", "empty", "hit"); }

async function run(fn) {
  if (busy) return;
  busy = true; hiding = false; render();
  try { await fn(); } catch (e) { say(p(e.message, "bad-text")); }
  busy = false; render();
}
async function hideAt(place) {
  await run(async () => { S = await api("/hide", { item, place }); say(p(`The ${item} is now in: ${place}. The robot wasn't told.`)); });
}
async function trip() {
  const r = await api("/fetch", { item });
  clear();
  const log = document.createElement("ol");
  say(p(`Looking for the ${item}…`, "big"), log);
  for (const s of r.steps) {
    paint(s.belief);
    const q = P[s.place].g.classList;
    q.add("looking");
    const [x, y] = AT[s.place];
    go([x, y + 40]);
    await wait(800);
    q.remove("looking");
    q.add(s.found ? "hit" : "empty");
    const li = document.createElement("li");
    li.textContent = `${s.place}: ${s.found ? "found it" : s.overlooked && $("truth").checked ? "it was there, but the robot overlooked it" : "not seen"} (it was ${Math.round(s.belief[s.place] * 100)}% sure)`;
    log.append(li);
    await wait(350);
  }
  S = r.state;
  const w = r.without_memory;
  say(p(r.ok ? `Found the ${item} in ${r.seconds} s` : `Gave up on the ${item} after ${r.seconds} s`, "big"),
    p(w.ok ? `Without memory: ${w.seconds} s, ${w.places.length} places.` : `Without memory: not found in ${w.seconds} s.`, "muted"), log);
  await wait(500);
  clear(); go(HOME);
  return r;
}
async function start() {
  build();
  S = await api("");
  for (const n of Object.keys(S.items)) {
    const b = document.createElement("button");
    b.className = "btn"; b.textContent = n;
    b.onclick = () => { if (!busy) { item = n; clear(); render(); } };
    $("items").append(b);
  }
  for (const r of S.recipes) $("recipe").append(new Option(`${r.name} (${r.needs.join(", ")})`, r.name));
  render();
}
$("fetch").onclick = () => run(trip);
$("hide").onclick = () => { hiding = !hiding; render(); if (hiding) say(p(`Click the place where you want to hide the ${item}.`)); };
$("wait").onclick = () => run(async () => { S = await api("/wait", { hours: 6 }); say(p("Six hours passed. People may have moved things, so the robot is less sure.")); });
$("truth").onchange = () => render();
$("cook").onclick = () => run(async () => {
  const r = S.recipes.find((x) => x.name === $("recipe").value);
  let sec = 0, bare = 0, got = 0;
  for (const n of r.needs) { item = n; render(); const t = await trip(); sec += t.seconds; bare += t.without_memory.seconds; got += t.ok; }
  say(p(`${r.name}: ${got} of ${r.needs.length} ingredients in ${sec} s`, "big"), p(`Without memory: ${bare} s.`, "muted"));
});
start().catch((e) => say(p(e.message, "bad-text")));
