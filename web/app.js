const $ = (id) => document.getElementById(id);

const STRIP_EFFECTS = [
  ["off", "off — apagado"],
  ["static", "static — color térmico fijo"],
  ["breathe", "breathe — respiración"],
  ["rainbow", "rainbow — arcoíris"],
  ["wave", "wave — onda térmica"],
  ["comet", "comet — barrido con cola"],
  ["visor", "visor — barra rebotando"],
];
const RING_EFFECTS = [
  ["off", "off — apagado"],
  ["static", "static — color térmico fijo"],
  ["breathe", "breathe — respiración"],
  ["rainbow", "rainbow — arcoíris girando"],
  ["wave", "wave — onda alrededor del anillo"],
  ["comet", "comet — cometa circular"],
];
const GPU_SLOTS = {0: "PCI_2", 1: "PCI_1"};
const STATE_LABELS = {free: "LIBRE", loaded: "MODELO CARGADO", active: "ACTIVA", unknown: "—"};

let cfg = null;
let lastState = null;
let profiles = [];
let activeProfile = "";
let schedules = [];
let scheduleActive = "";
let activeTab = "panel";
let loadingForms = false;
let dirty = false;
let toastTimer = null;

async function api(path, opts) {
  const r = await fetch(path, opts);
  const txt = await r.text();
  let data = null;
  try { data = txt ? JSON.parse(txt) : null; } catch (e) { data = null; }
  if (!r.ok) throw new Error((data && data.error) || ("HTTP " + r.status));
  return data;
}

function toast(msg, err) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.toggle("err", !!err);
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2800);
}

function safeHex(v, fallback = "000000") {
  const s = String(v || "").replace("#", "").toUpperCase();
  return /^[0-9A-F]{6}$/.test(s) ? s : fallback;
}

function hexToRgba(hex, a) {
  const h = safeHex(hex);
  const r = parseInt(h.slice(0, 2), 16) || 0;
  const g = parseInt(h.slice(2, 4), 16) || 0;
  const b = parseInt(h.slice(4, 6), 16) || 0;
  return `rgba(${r},${g},${b},${a})`;
}

function fmtUptime(sec) {
  sec = Math.floor(sec || 0);
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m ${sec % 60}s`;
}

/* ------------------------------------------------------------- tabs -------- */
function setTab(name, focus) {
  activeTab = name;
  const tabs = Array.from(document.querySelectorAll(".tab"));
  tabs.forEach(b => {
    const on = b.dataset.tab === name;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
    b.tabIndex = on ? 0 : -1;
    if (on && focus) b.focus();
  });
  document.querySelectorAll(".view").forEach(v => v.classList.toggle("active", v.id === "view-" + name));
  $("saveBar").classList.toggle("visible", name !== "panel" && name !== "schedules");
  if (name !== "panel" && name !== "schedules" && !cfg) loadConfig();
  if (name === "schedules") openSchedulesTab();
}

const tabButtons = Array.from(document.querySelectorAll(".tab"));
tabButtons.forEach((b, i) => {
  b.addEventListener("click", () => setTab(b.dataset.tab));
  b.addEventListener("keydown", (ev) => {
    let ni = null;
    if (ev.key === "ArrowRight") ni = (i + 1) % tabButtons.length;
    else if (ev.key === "ArrowLeft") ni = (i - 1 + tabButtons.length) % tabButtons.length;
    else if (ev.key === "Home") ni = 0;
    else if (ev.key === "End") ni = tabButtons.length - 1;
    if (ni !== null) {
      ev.preventDefault();
      setTab(tabButtons[ni].dataset.tab, true);
    }
  });
});

/* ------------------------------------------------------------- config ------ */
function fillSelect(el, options, val) {
  el.innerHTML = "";
  options.forEach(([v, label]) => {
    const o = document.createElement("option");
    o.value = v; o.textContent = label;
    el.appendChild(o);
  });
  el.value = val;
}

function setVal(id, val) {
  const el = $(id);
  if (!el) return;
  if (el.type === "checkbox") el.checked = !!val;
  else el.value = val;
  if (el.type === "range") updateRangeLabel(id);
}

function updateRangeLabel(id) {
  const map = {
    "cfg-strip_idle_brightness": "v-strip_idle_b",
    "cfg-strip_brightness_active": "v-strip_active_b",
    "cfg-rings_brightness_idle": "v-rings_idle_b",
    "cfg-rings_brightness_active": "v-rings_active_b",
    "cfg-gpu_active_brightness": "v-gpu_active_b",
  };
  const span = $(map[id]);
  if (span) span.textContent = Math.round(parseFloat($(id).value) * 100) + "%";
}

function addOptionRow(container, opts) {
  const row = document.createElement("div");
  row.className = "row";
  row.innerHTML = `
    <input type="number" class="w-temp temp" step="1" min="-20" max="120" aria-label="Temperatura del punto">
    <input type="color" class="color-in color" aria-label="Color del punto">
    <input type="text" class="hex-in hex" maxlength="6" spellcheck="false" aria-label="Color hexadecimal">
    <button class="del" type="button" title="Eliminar" aria-label="Eliminar punto">✕</button>`;
  row.querySelector(".temp").value = opts.temp;
  row.querySelector(".color").value = "#" + opts.hex;
  row.querySelector(".hex").value = opts.hex;
  row.querySelector(".color").addEventListener("input", (e) => {
    const h = e.target.value.slice(1).toUpperCase();
    row.querySelector(".hex").value = h;
    row.querySelector(".hex").dataset.syncing = "1";
    markDirty();
  });
  row.querySelector(".hex").addEventListener("input", (e) => {
    const h = e.target.value.replace("#", "").toUpperCase().replace(/[^0-9A-F]/g, "").slice(0, 6);
    e.target.value = h;
    if (h.length === 6) row.querySelector(".color").value = "#" + h;
    markDirty();
  });
  row.querySelector(".temp").addEventListener("input", markDirty);
  row.querySelector(".del").addEventListener("click", () => {
    if (container.children.length > 2) { row.remove(); markDirty(); }
    else toast("Mínimo 2 puntos", true);
  });
  container.appendChild(row);
}

function addCurveRow(container, temp, pwm) {
  const row = document.createElement("div");
  row.className = "row";
  row.innerHTML = `
    <input type="number" class="w-temp temp" step="1" min="20" max="110" aria-label="Temperatura de la curva">
    <input type="number" class="w-pwm pwm" step="1" min="0" max="255" aria-label="PWM de la curva">
    <button class="del" type="button" title="Eliminar" aria-label="Eliminar punto de curva">✕</button>`;
  row.querySelector(".temp").value = temp;
  row.querySelector(".pwm").value = pwm;
  row.querySelector(".temp").addEventListener("input", markDirty);
  row.querySelector(".pwm").addEventListener("input", markDirty);
  row.querySelector(".del").addEventListener("click", () => {
    if (container.children.length > 2) { row.remove(); markDirty(); }
    else toast("Mínimo 2 puntos", true);
  });
  container.appendChild(row);
}

function populateForms() {
  loadingForms = true;
  const e = cfg.effects;
  fillSelect($("fx-strip_idle"), STRIP_EFFECTS, e.strip_idle);
  fillSelect($("fx-strip_active"), STRIP_EFFECTS, e.strip_active);
  fillSelect($("fx-rings_idle"), RING_EFFECTS, e.rings_idle);
  fillSelect($("fx-rings_active"), RING_EFFECTS, e.rings_active);
  setVal("cfg-fx_breathe_period_s", e.breathe_period_s);
  setVal("cfg-fx_rainbow_speed", e.rainbow_speed);
  setVal("cfg-fx_wave_speed", e.wave_speed);

  setVal("cfg-strip_idle_brightness", cfg.strip.idle_brightness);
  setVal("cfg-strip_brightness_active", cfg.strip.brightness_active);
  setVal("cfg-strip_sweep_speed_leds_s", cfg.strip.sweep_speed_leds_s);
  setVal("cfg-strip_trail_len", cfg.strip.trail_len);
  setVal("cfg-strip_leds", cfg.strip.leds != null ? cfg.strip.leds : 46);
  const useg = cfg.strip.u_segments || [17, 12, 17];
  setVal("cfg-strip_u_left", useg[0]);
  setVal("cfg-strip_u_front", useg[1]);
  setVal("cfg-strip_u_right", useg[2]);
  setVal("cfg-rings_brightness_idle", cfg.rings.brightness_idle);
  setVal("cfg-rings_brightness_active", cfg.rings.brightness_active);

  const stops = $("heatStops");
  stops.innerHTML = "";
  cfg.heat_stops.forEach(([t, c]) => addOptionRow(stops, {temp: t, hex: c}));
  const curve = $("fanCurve");
  curve.innerHTML = "";
  cfg.fans.curve.forEach(([t, p]) => addCurveRow(curve, t, p));

  setVal("cfg-fans_enabled", cfg.fans.enabled);
  setVal("cfg-fans_case_pwm", cfg.fans.case_pwm);
  setVal("cfg-fans_cpu_pwm", cfg.fans.cpu_pwm);
  setVal("cfg-fans_pwm_deadband", cfg.fans.pwm_deadband);
  setVal("cfg-fans_smooth_fall_c_per_s", cfg.fans.smooth_fall_c_per_s);
  setVal("cfg-cpu_boost_enabled", cfg.fans.cpu_boost.enabled);
  setVal("cfg-cpu_boost_temp", cfg.fans.cpu_boost.gpu_temp_c);

  const g = cfg.gpu_leds;
  setVal("cfg-gpu_leds_enabled", g.enabled);
  setVal("cfg-gpu_free_vram_mb", g.free_vram_mb);
  setVal("cfg-gpu_active_util_pct", g.active_util_pct);
  setVal("cfg-gpu_active_util_exit_pct", g.active_util_exit_pct != null ? g.active_util_exit_pct : 5);
  setVal("cfg-gpu_active_power_w", g.active_power_w);
  setVal("cfg-gpu_active_confirm_s", g.active_confirm_s != null ? g.active_confirm_s : 2);
  setVal("cfg-gpu_hold_active_s", g.hold_active_s);
  setVal("cfg-gpu_free_color", "#" + g.free_color.replace("#", ""));
  setVal("cfg-gpu_loaded_color", "#" + g.loaded_color.replace("#", ""));
  setVal("cfg-gpu_active_brightness", g.active_brightness);
  setVal("cfg-poll_interval", cfg.poll_interval);
  setVal("cfg-fps", cfg.fps);
  $("connInfo").textContent =
    `OpenRGB SDK ${cfg.openrgb.host}:${cfg.openrgb.port} · device ${cfg.openrgb.device_index}` +
    ` · zonas ${JSON.stringify(cfg.openrgb.zone_sizes || [])}` +
    ` · Web ${cfg.web.host}:${cfg.web.port}`;
  updateEffectHints();
  loadingForms = false;
  setDirty(false);
}

function updateEffectHints() {
  if (!cfg) return;
  const n = cfg.strip && cfg.strip.leds != null ? ` · ${cfg.strip.leds} LEDs` : "";
  const rn = cfg.rings && cfg.rings.leds != null ? ` · ${cfg.rings.leds} LEDs ×4 (espejo)` : "";
  $("stripEffects").textContent = `idle: ${cfg.effects.strip_idle} · activo: ${cfg.effects.strip_active}${n}`;
  $("ringEffects").textContent = `idle: ${cfg.effects.rings_idle} · activo: ${cfg.effects.rings_active}${rn}`;
}

function markDirty() {
  if (loadingForms) return;
  setDirty(true);
  updateEffectHints();
}

function setDirty(v) {
  dirty = v;
  const st = $("saveStatus");
  st.textContent = v ? "Cambios sin guardar" : "Sin cambios";
  st.className = "save-status" + (v ? "" : "");
}

function collectConfig() {
  const c = JSON.parse(JSON.stringify(cfg));
  c.effects.strip_idle = $("fx-strip_idle").value;
  c.effects.strip_active = $("fx-strip_active").value;
  c.effects.rings_idle = $("fx-rings_idle").value;
  c.effects.rings_active = $("fx-rings_active").value;
  c.effects.breathe_period_s = parseFloat($("cfg-fx_breathe_period_s").value);
  c.effects.rainbow_speed = parseFloat($("cfg-fx_rainbow_speed").value);
  c.effects.wave_speed = parseFloat($("cfg-fx_wave_speed").value);

  c.strip.idle_brightness = parseFloat($("cfg-strip_idle_brightness").value);
  c.strip.brightness_active = parseFloat($("cfg-strip_brightness_active").value);
  c.strip.sweep_speed_leds_s = parseFloat($("cfg-strip_sweep_speed_leds_s").value);
  c.strip.trail_len = parseInt($("cfg-strip_trail_len").value, 10);
  c.strip.leds = parseInt($("cfg-strip_leds").value, 10);
  c.strip.u_segments = [
    parseInt($("cfg-strip_u_left").value, 10),
    parseInt($("cfg-strip_u_front").value, 10),
    parseInt($("cfg-strip_u_right").value, 10),
  ];
  c.rings.brightness_idle = parseFloat($("cfg-rings_brightness_idle").value);
  c.rings.brightness_active = parseFloat($("cfg-rings_brightness_active").value);

  c.heat_stops = Array.from($("heatStops").children).map(row => [
    parseFloat(row.querySelector(".temp").value),
    row.querySelector(".hex").value.toUpperCase()
  ]);
  c.fans.curve = Array.from($("fanCurve").children).map(row => [
    parseFloat(row.querySelector(".temp").value),
    parseInt(row.querySelector(".pwm").value, 10)
  ]);

  c.fans.enabled = $("cfg-fans_enabled").checked;
  c.fans.case_pwm = parseInt($("cfg-fans_case_pwm").value, 10);
  c.fans.cpu_pwm = parseInt($("cfg-fans_cpu_pwm").value, 10);
  c.fans.pwm_deadband = parseInt($("cfg-fans_pwm_deadband").value, 10);
  c.fans.smooth_fall_c_per_s = parseFloat($("cfg-fans_smooth_fall_c_per_s").value);
  c.fans.cpu_boost.enabled = $("cfg-cpu_boost_enabled").checked;
  c.fans.cpu_boost.gpu_temp_c = parseFloat($("cfg-cpu_boost_temp").value);

  const g = c.gpu_leds;
  g.enabled = $("cfg-gpu_leds_enabled").checked;
  g.free_vram_mb = parseFloat($("cfg-gpu_free_vram_mb").value);
  g.active_util_pct = parseFloat($("cfg-gpu_active_util_pct").value);
  g.active_util_exit_pct = parseFloat($("cfg-gpu_active_util_exit_pct").value);
  g.active_power_w = parseFloat($("cfg-gpu_active_power_w").value);
  g.active_confirm_s = parseFloat($("cfg-gpu_active_confirm_s").value);
  g.hold_active_s = parseFloat($("cfg-gpu_hold_active_s").value);
  g.free_color = $("cfg-gpu_free_color").value.slice(1).toUpperCase();
  g.loaded_color = $("cfg-gpu_loaded_color").value.slice(1).toUpperCase();
  g.active_brightness = parseFloat($("cfg-gpu_active_brightness").value);
  c.poll_interval = parseFloat($("cfg-poll_interval").value);
  c.fps = parseInt($("cfg-fps").value, 10);
  return c;
}

async function loadConfig() {
  try {
    cfg = await api("/api/config");
    populateForms();
  } catch (e) {
    toast("No pude cargar config: " + e.message, true);
  }
}

function validateForms() {
  const inputs = document.querySelectorAll("#view-effects input, #view-fans input, #view-gpu input");
  for (const el of inputs) {
    if (el.type === "number" && (el.value === "" || !Number.isFinite(Number(el.value)))) {
      toast("Valor numérico inválido en " + (el.id || "campo"), true);
      el.focus();
      return false;
    }
    if (!el.checkValidity()) {
      if (el.reportValidity) el.reportValidity();
      toast("Revisá los valores fuera de rango", true);
      return false;
    }
  }
  return true;
}

async function saveConfig() {
  if (!cfg || !validateForms()) return;
  const payload = collectConfig();
  const btn = $("saveBtn");
  btn.disabled = true;
  try {
    const res = await api("/api/config", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    cfg = payload;
    setDirty(false);
    updateEffectHints();
    const rr = (res && res.requires_restart) || [];
    if (rr.length) {
      $("saveStatus").textContent = "Guardado · requiere reinicio: " + rr.join("; ");
      $("saveStatus").className = "save-status err";
      toast("Guardado, pero requiere reinicio: " + rr.join("; "), true);
    } else {
      $("saveStatus").textContent = "Guardado ✓";
      $("saveStatus").className = "save-status ok";
      toast("Configuración guardada y aplicada");
    }
  } catch (e) {
    $("saveStatus").textContent = "Error: " + e.message;
    $("saveStatus").className = "save-status err";
    toast("Error al guardar: " + e.message, true);
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------------------- state ------- */
function renderGpuCards(state) {
  const wrap = $("gpuCards");
  if (!state.gpus || state.gpus.length === 0) {
    wrap.innerHTML = `<div class="hint">Sin datos de nvidia-smi</div>`;
    return;
  }
  wrap.innerHTML = state.gpus.map(g => {
    const st = g.state || "unknown";
    const slot = GPU_SLOTS[g.index] || "";
    const vramGb = (g.vram_mb / 1024).toFixed(1);
    const util = Math.max(0, Math.min(100, g.util || 0));
    const led = safeHex(g.led);
    return `
    <div class="gpu-card">
      <div class="gpu-top">
        <div class="gpu-name">GPU${g.index} <span class="slot">${slot}</span></div>
        <span class="state-pill ${st}">${STATE_LABELS[st] || st}</span>
      </div>
      <div class="gpu-temp-row">
        <div class="gpu-temp mono">${g.temp != null ? Math.round(g.temp) : "—"}<span>°C</span></div>
        <div style="margin-left:auto" class="led-wrap" title="Color LED GPU (${led})">
          <span class="mono small">LED</span>
          <span class="led-swatch" style="background:#${led};box-shadow:0 0 10px ${hexToRgba(led, 0.55)}"></span>
        </div>
      </div>
      <div class="gpu-bars">
        <div class="mini-label"><span>util</span><span>${util.toFixed(0)}%</span></div>
        <div class="meter"><div class="meter-fill warm" style="width:${util}%"></div></div>
        <div class="lef"></div>
      </div>
      <div class="gpu-foot">
        <span>${(g.power_w || 0).toFixed(0)} W</span>
        <span>VRAM ${vramGb} GiB</span>
      </div>
    </div>`;
  }).join("");
}

function renderLighting(state) {
  const l = state.lighting || {};
  const strip = (l.strip || []).map(c => safeHex(c));
  if (strip.length) {
    let L, F, R;
    const segs = cfg && cfg.strip && Array.isArray(cfg.strip.u_segments) ? cfg.strip.u_segments : null;
    if (segs && segs.length === 3) {
      [L, F, R] = segs.map(x => parseInt(x, 10) || 0);
    } else {
      L = Math.round(strip.length * 430 / 1140);
      F = Math.round(strip.length * 280 / 1140);
      R = Math.max(0, strip.length - L - F);
    }
    if (L + F + R !== strip.length) {
      L = Math.round(strip.length * 430 / 1140);
      F = Math.round(strip.length * 280 / 1140);
      R = Math.max(0, strip.length - L - F);
    }
    const grad = (start, count, dir) => {
      if (count <= 0) return "#080c12";
      const stops = [];
      for (let k = 0; k < count; k++) {
        const pct = count === 1 ? 50 : (k / (count - 1) * 100);
        stops.push(`#${strip[start + k] || "000000"} ${pct.toFixed(1)}%`);
      }
      return `linear-gradient(${dir}, ${stops.join(",")})`;
    };
    $("stripLeft").style.background = grad(0, L, "to bottom");
    $("stripFront").style.background = grad(L, F, "to right");
    $("stripRight").style.background = grad(L + F, R, "to top");
  }
  const ringColors = (Array.isArray(l.rings) ? l.rings : [l.rings]).map(c => safeHex(c));
  const nring = Math.max(1, ringColors.length);
  const rstep = 360 / nring;
  const ringStops = ringColors.map((c, i) =>
    `#${c} ${(i * rstep).toFixed(2)}deg ${((i + 1) * rstep).toFixed(2)}deg`);
  const ringBg = `conic-gradient(from 0deg, ${ringStops.join(",")})`;
  let rr = 0, gg = 0, bb = 0;
  ringColors.forEach(c => {
    rr += parseInt(c.slice(0, 2), 16);
    gg += parseInt(c.slice(2, 4), 16);
    bb += parseInt(c.slice(4, 6), 16);
  });
  const ringGlow = `rgba(${Math.round(rr / nring)},${Math.round(gg / nring)},${Math.round(bb / nring)},0.55)`;
  document.querySelectorAll("#ringsPreview .ring-dot").forEach(el => {
    el.style.background = ringBg;
    el.style.boxShadow = `0 0 10px ${ringGlow}`;
  });

  const logos = $("gpuLogos");
  if (logos) {
    const gpus = state.gpus || [];
    logos.innerHTML = gpus.map(g => {
      const led = safeHex(g.led);
      const isOff = !parseInt(led, 16);
      const color = isOff ? "#1a2330" : "#" + led;
      const glow = isOff ? "transparent" : hexToRgba(led, 0.55);
      const active = g.state === "active" ? " active" : "";
      return `<div class="zotac-item">
        <div class="zotac-plate"><div class="zotac-logo${active}" style="--led:${color};--led-glow:${glow}"></div></div>
        <div class="zotac-label mono">GPU${g.index} · ${GPU_SLOTS[g.index] || ""} · ${led}</div>
      </div>`;
    }).join("");
    const hint = $("gpuLedHint");
    if (hint) hint.textContent = gpus.map(g => `GPU${g.index} ${g.state} #${safeHex(g.led)}`).join(" · ");
  }

  const sdk = state.sdk || {};
  let lh;
  if (state.manual) lh = "manual · LEDs pausados";
  else if (!l.or_connected) lh = "OpenRGB desconectado";
  else if (sdk.last_ack_status != null && sdk.last_ack_status !== 0) lh = `ACK error ${sdk.last_ack_status} (${sdk.acks_err})`;
  else if (sdk.last_ack_status === 0) lh = "reactivo · ACK ok";
  else lh = "reactivo · esperando ACK";
  $("lightHint").textContent = lh;

  const sensors = state.sensors || {};
  $("gpuHint").textContent = "nvidia-smi · " + (sensors.gpu_age_s != null ? "hace " + sensors.gpu_age_s + "s" : "sin datos");
}

function renderSparkline(svgId, vals, lo, hi, color) {
  const el = $(svgId);
  if (!el) return;
  el.innerHTML = "";
  const n = vals.length;
  if (!n) return;
  const pts = [];
  for (let i = 0; i < n; i++) {
    const v = vals[i];
    if (v === null || v === undefined || !Number.isFinite(Number(v))) continue;
    const frac = Math.max(0, Math.min(1, (Number(v) - lo) / (hi - lo)));
    const x = n === 1 ? 150 : (i / (n - 1)) * 300;
    const y = 42 - frac * 38;
    pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
  }
  const ns = "http://www.w3.org/2000/svg";
  if (pts.length >= 2) {
    const poly = document.createElementNS(ns, "polyline");
    poly.setAttribute("points", pts.join(" "));
    poly.setAttribute("fill", "none");
    poly.setAttribute("stroke", color);
    poly.setAttribute("stroke-width", "1.6");
    poly.setAttribute("stroke-linejoin", "round");
    poly.setAttribute("stroke-linecap", "round");
    poly.setAttribute("vector-effect", "non-scaling-stroke");
    el.appendChild(poly);
  } else if (pts.length === 1) {
    const [x, y] = pts[0].split(",");
    const c = document.createElementNS(ns, "circle");
    c.setAttribute("cx", x); c.setAttribute("cy", y); c.setAttribute("r", "2");
    c.setAttribute("fill", color);
    el.appendChild(c);
  }
}

function renderHistory(state) {
  const h = state.history || {};
  const pts = Array.isArray(h.points) ? h.points : [];
  renderSparkline("sparkG0", pts.map(p => p[1]), 20, 95, "#60a5fa");
  renderSparkline("sparkG1", pts.map(p => p[2]), 20, 95, "#22d3ee");
  renderSparkline("sparkCpu", pts.map(p => p[3]), 20, 95, "#fbbf24");
  renderSparkline("sparkPwm", pts.map(p => p[4]), 0, 255, "#38bdf8");
  const last = pts.length ? pts[pts.length - 1] : null;
  const fmtTemp = v => v == null ? "—" : Math.round(v) + "°C";
  $("sparkG0Val").textContent = last ? fmtTemp(last[1]) : "—";
  $("sparkG1Val").textContent = last ? fmtTemp(last[2]) : "—";
  $("sparkCpuVal").textContent = last ? (last[3] == null ? "—" : last[3].toFixed(1) + "°C") : "—";
  $("sparkPwmVal").textContent = last && last[4] != null ? String(last[4]) : "—";
  const span = pts.length ? Math.max(0, Math.round(pts[pts.length - 1][0] - pts[0][0])) : 0;
  $("histHint").textContent = pts.length ? `${pts.length} pts · ${span}s` : "sin datos aún";

  const evList = $("eventList");
  evList.innerHTML = "";
  const events = (state.events || []).slice().reverse();
  if (!events.length) {
    const li = document.createElement("li");
    li.textContent = "Sin eventos";
    evList.appendChild(li);
    return;
  }
  events.forEach(e => {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "mono";
    t.textContent = new Date((e.t || 0) * 1000).toLocaleTimeString("es-AR", {hour12: false});
    const s = document.createElement("span");
    s.textContent = String(e.text || "");
    li.append(t, s);
    evList.appendChild(li);
  });
}

function renderPanel(state) {
  lastState = state;
  const l = state.lighting || {};
  const fans = state.fans || {};

  $("uptimeChip").textContent = "up " + fmtUptime(state.uptime_s);
  $("updateChip").textContent = "en vivo · " + new Date().toLocaleTimeString("es-AR", {hour12: false});

  const mb = $("manualBtn");
  mb.textContent = state.manual ? "Manual LEDs: ON · click para reanudar" : "Manual LEDs: OFF · click para pausar";
  mb.classList.toggle("active", !!state.manual);

  renderGpuCards(state);
  renderLighting(state);
  renderHistory(state);

  $("tmaxValue").textContent = state.tmax != null ? Math.round(state.tmax) + "°" : "—";
  $("cpuTemp").textContent = state.cpu_temp != null ? state.cpu_temp.toFixed(1) + " °C" : "—";
  $("systin").textContent = state.systin != null ? state.systin.toFixed(1) + " °C" : "—";
  $("glowVal").textContent = (l.glow != null ? l.glow.toFixed(2) : "—");
  $("glowBar").style.width = Math.round((l.glow || 0) * 100) + "%";

  const fe = $("fansEnabledPill");
  fe.textContent = fans.enabled ? "ON" : "OFF";
  fe.className = "pill " + (fans.enabled ? "ok" : "off");

  const c = fans.case || {};
  if (c.pwm != null) {
    $("casePwm").textContent = `${c.pwm} · ${Math.round(c.pwm / 255 * 100)}%`;
    $("casePwmBar").style.width = Math.round(c.pwm / 255 * 100) + "%";
  } else {
    $("casePwm").textContent = "—"; $("casePwmBar").style.width = "0%";
  }
  $("casePwmMode").textContent = c.enable === 5 ? "AUTO" : c.enable === 0 ? "FULL" : c.enable === 1 ? "MANUAL" : "—";
  $("caseRpm").textContent = c.rpm ? `${c.rpm} RPM` : "sin tach (hub)";

  const p = fans.cpu || {};
  if (p.pwm != null) {
    $("cpuPwm").textContent = `${p.pwm} · ${Math.round(p.pwm / 255 * 100)}%`;
    $("cpuPwmBar").style.width = Math.round(p.pwm / 255 * 100) + "%";
  } else {
    $("cpuPwm").textContent = "—"; $("cpuPwmBar").style.width = "0%";
  }
  $("cpuPwmMode").textContent = p.enable === 5 ? "AUTO BIOS" : (p.enable === 1 && p.pwm >= 250) ? "BOOST FULL" : p.enable === 1 ? "MANUAL" : "—";
  $("cpuRpm").textContent = p.rpm ? `${p.rpm} RPM` : "—";

  if (cfg) updateEffectHints();
}

async function pollState() {
  try {
    const state = await api("/api/state");
    renderPanel(state);
  } catch (e) {
    $("updateChip").textContent = "sin conexión";
  } finally {
    setTimeout(pollState, 1000);
  }
}

/* ------------------------------------------------------------- events ------ */
async function toggleManual() {
  const cur = lastState && lastState.manual;
  try {
    await api("/api/manual", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({enabled: !cur}),
    });
    toast(!cur ? "Modo manual ON: LEDs reactivos pausados" : "Modo manual OFF: LEDs reactivos reanudados");
  } catch (e) {
    toast("Error: " + e.message, true);
  }
}

/* ------------------------------------------------------------- perfiles ---- */
function renderProfileOptions(selected) {
  const sel = $("profileSelect");
  sel.innerHTML = "";
  if (!profiles.length) {
    const o = document.createElement("option");
    o.value = "";
    o.textContent = "(sin perfiles)";
    sel.appendChild(o);
    $("profileApplyBtn").disabled = true;
    $("profileDeleteBtn").disabled = true;
    $("profilesHint").textContent = "Guardá la config actual como perfil";
    return;
  }
  $("profileApplyBtn").disabled = false;
  $("profileDeleteBtn").disabled = false;
  profiles.forEach(name => {
    const o = document.createElement("option");
    o.value = name;
    o.textContent = name;
    sel.appendChild(o);
  });
  if (selected && profiles.includes(selected)) sel.value = selected;
  else if (activeProfile && profiles.includes(activeProfile)) sel.value = activeProfile;
  $("profilesHint").textContent = activeProfile ? `activo: ${activeProfile}` : `${profiles.length} perfil(es)`;
}

async function loadProfiles(selected) {
  try {
    const r = await api("/api/profiles");
    profiles = r.profiles || [];
    renderProfileOptions(selected);
  } catch (e) {
    toast("No pude leer perfiles: " + e.message, true);
  }
}

async function saveProfile() {
  if (!cfg) return;
  if (!validateForms()) return;
  const suggested = activeProfile || "noche";
  const name = (window.prompt("Nombre del perfil (letras, números, espacio, - o _)", suggested) || "").trim();
  if (!name) return;
  const config = collectConfig();
  try {
    const r = await api("/api/profiles/save", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name, config}),
    });
    activeProfile = name;
    profiles = r.profiles || profiles;
    renderProfileOptions(name);
    $("saveStatus").textContent = "Perfil guardado: " + name;
    $("saveStatus").className = "save-status ok";
    toast("Perfil guardado: " + name);
  } catch (e) {
    toast("No pude guardar perfil: " + e.message, true);
  }
}

async function applyProfile() {
  const name = $("profileSelect").value;
  if (!name) return;
  if (dirty && !window.confirm("Hay cambios sin guardar; ¿aplicar el perfil igual?")) return;
  try {
    const r = await api("/api/profiles/load", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name}),
    });
    activeProfile = name;
    await loadConfig();
    renderProfileOptions(name);
    const rr = (r && r.requires_restart) || [];
    if (rr.length) {
      $("saveStatus").textContent = "Perfil aplicado · requiere reinicio: " + rr.join("; ");
      $("saveStatus").className = "save-status err";
      toast("Perfil aplicado, pero requiere reinicio: " + rr.join("; "), true);
    } else {
      toast("Perfil aplicado: " + name);
    }
  } catch (e) {
    toast("No pude aplicar perfil: " + e.message, true);
  }
}

async function deleteProfile() {
  const name = $("profileSelect").value;
  if (!name) return;
  if (!window.confirm(`¿Eliminar el perfil "${name}"?`)) return;
  try {
    const r = await api("/api/profiles/delete", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name}),
    });
    if (activeProfile === name) activeProfile = "";
    profiles = r.profiles || [];
    renderProfileOptions();
    toast("Perfil eliminado: " + name);
  } catch (e) {
    toast("No pude eliminar perfil: " + e.message, true);
  }
}

$("profileApplyBtn").addEventListener("click", applyProfile);
$("profileSaveBtn").addEventListener("click", saveProfile);
$("profileDeleteBtn").addEventListener("click", deleteProfile);

/* ------------------------------------------------------------- horarios ---- */
const DAY_LABELS = ["L", "M", "X", "J", "V", "S", "D"];
const DAY_TITLES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"];

function createScheduleRow(rule) {
  const row = document.createElement("div");
  row.className = "sched-row";
  const name = document.createElement("input");
  name.type = "text"; name.className = "sched-name"; name.placeholder = "nombre"; name.maxLength = 40;
  name.setAttribute("aria-label", "Nombre de la regla");
  name.value = rule.name || "";
  const prof = document.createElement("select");
  prof.className = "sched-profile";
  prof.setAttribute("aria-label", "Perfil a aplicar");
  if (!profiles.length) {
    const o = document.createElement("option");
    o.value = ""; o.textContent = "(sin perfiles)";
    prof.appendChild(o);
  }
  profiles.forEach(p => {
    const o = document.createElement("option");
    o.value = p; o.textContent = p;
    prof.appendChild(o);
  });
  if (rule.profile && profiles.includes(rule.profile)) prof.value = rule.profile;
  const start = document.createElement("input");
  start.type = "time"; start.className = "sched-start"; start.setAttribute("aria-label", "Hora de inicio");
  start.value = rule.start || "22:00";
  const end = document.createElement("input");
  end.type = "time"; end.className = "sched-end"; end.setAttribute("aria-label", "Hora de fin");
  end.value = rule.end || "07:00";
  const daysWrap = document.createElement("span");
  daysWrap.className = "sched-days";
  const ruleDays = new Set(Array.isArray(rule.days) && rule.days.length ? rule.days : [0, 1, 2, 3, 4, 5, 6]);
  DAY_LABELS.forEach((lbl, idx) => {
    const lab = document.createElement("label");
    lab.title = DAY_TITLES[idx];
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.className = "sched-day"; cb.dataset.day = String(idx);
    cb.checked = ruleDays.has(idx);
    cb.setAttribute("aria-label", DAY_TITLES[idx]);
    lab.appendChild(cb);
    const sp = document.createElement("span");
    sp.textContent = lbl;
    lab.appendChild(sp);
    daysWrap.appendChild(lab);
  });
  const enabledWrap = document.createElement("label");
  enabledWrap.className = "sched-enabled";
  const en = document.createElement("input");
  en.type = "checkbox"; en.className = "sched-enabled-cb";
  en.checked = rule.enabled !== false;
  enabledWrap.appendChild(en);
  const enTxt = document.createElement("span"); enTxt.textContent = "ON";
  enabledWrap.appendChild(enTxt);
  const del = document.createElement("button");
  del.type = "button"; del.className = "del"; del.textContent = "✕";
  del.title = "Eliminar regla"; del.setAttribute("aria-label", "Eliminar regla");
  del.addEventListener("click", () => row.remove());
  row.append(name, prof, start, end, daysWrap, enabledWrap, del);
  return row;
}

function renderScheduleRows() {
  const wrap = $("scheduleRows");
  wrap.innerHTML = "";
  schedules.forEach(rule => wrap.appendChild(createScheduleRow(rule)));
  updateScheduleStatus();
}

function updateScheduleStatus() {
  const el = $("scheduleStatus");
  if (!el) return;
  el.textContent = scheduleActive ? `activo ahora: ${scheduleActive}` : "sin regla activa";
}

function collectSchedules() {
  const rows = Array.from(document.querySelectorAll("#scheduleRows .sched-row"));
  return rows.map(row => ({
    name: row.querySelector(".sched-name").value.trim(),
    profile: row.querySelector(".sched-profile").value,
    start: row.querySelector(".sched-start").value,
    end: row.querySelector(".sched-end").value,
    days: Array.from(row.querySelectorAll(".sched-day")).filter(cb => cb.checked).map(cb => parseInt(cb.dataset.day, 10)),
    enabled: row.querySelector(".sched-enabled-cb").checked,
  }));
}

async function loadSchedules() {
  try {
    const r = await api("/api/schedules");
    schedules = r.schedules || [];
    scheduleActive = r.active || "";
    renderScheduleRows();
  } catch (e) {
    toast("No pude leer horarios: " + e.message, true);
  }
}

async function openSchedulesTab() {
  await loadProfiles();
  await loadSchedules();
}

async function saveSchedules() {
  const list = collectSchedules();
  for (const rule of list) {
    if (!rule.name) { toast("Cada regla necesita un nombre", true); return; }
    if (!rule.profile) { toast("Elegí un perfil para la regla " + rule.name, true); return; }
    if (!rule.start || !rule.end) { toast("Completá inicio y fin en " + rule.name, true); return; }
    if (!rule.days.length) { toast("Elegí al menos un día en " + rule.name, true); return; }
  }
  try {
    const r = await api("/api/schedules", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({schedules: list}),
    });
    schedules = r.schedules || [];
    scheduleActive = r.active || "";
    renderScheduleRows();
    toast("Horarios guardados");
  } catch (e) {
    toast("No pude guardar horarios: " + e.message, true);
  }
}

$("addScheduleBtn").addEventListener("click", () => {
  const row = createScheduleRow({name: "", profile: profiles[0] || "", start: "22:00", end: "07:00", days: [0,1,2,3,4,5,6], enabled: true});
  $("scheduleRows").appendChild(row);
  const inp = row.querySelector(".sched-name");
  if (inp) inp.focus();
});
$("saveSchedulesBtn").addEventListener("click", saveSchedules);

$("manualBtn").addEventListener("click", toggleManual);
$("saveBtn").addEventListener("click", saveConfig);
$("reloadBtn").addEventListener("click", loadConfig);
$("addStopBtn").addEventListener("click", () => {
  const rows = $("heatStops").children;
  const lastT = rows.length ? parseFloat(rows[rows.length - 1].querySelector(".temp").value) : 45;
  addOptionRow($("heatStops"), {temp: Math.min(120, lastT + 5), hex: "FFFFFF"});
  markDirty();
});
$("addCurveBtn").addEventListener("click", () => {
  const rows = $("fanCurve").children;
  const last = rows.length ? rows[rows.length - 1] : null;
  const t = last ? parseFloat(last.querySelector(".temp").value) + 5 : 50;
  const p = last ? parseInt(last.querySelector(".pwm").value, 10) : 100;
  addCurveRow($("fanCurve"), Math.min(110, t), Math.min(255, p));
  markDirty();
});

["effects", "fans", "gpu"].forEach(v => {
  const sec = $("view-" + v);
  sec.addEventListener("input", (ev) => {
    if (ev.target.type === "range") updateRangeLabel(ev.target.id);
    markDirty();
  });
  sec.addEventListener("change", markDirty);
});

/* init */
loadConfig();
loadProfiles();
pollState();
