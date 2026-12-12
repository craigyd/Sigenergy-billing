/* Settings: everything that used to be hardcoded, editable in the browser.
   Nothing here is written until Save succeeds, and the server validates again. */

const $ = (id) => document.getElementById(id);
const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const REGISTERS = [
  { key: "grid_import_kwh", mode: "counters", unit: "kWh",
    label: "Grid import total (kWh drawn from the grid)" },
  { key: "grid_export_kwh", mode: "counters", unit: "kWh",
    label: "Grid export total (kWh sent to the grid)" },
  { key: "grid_power_kw", mode: "power", unit: "kW", signedOnly: true,
    label: "Grid power (what is flowing right now)",
    direction: { id: "import-positive", flag: "import_is_positive",
                 yes: "Positive = drawing from the grid", no: "Positive = sending to the grid",
                 hint: "Test it while the sun is out: if the reading is negative and you are " +
                       "exporting, the first option is right." } },
  // Optional, shown in either mode. Leave the address empty to not read one.
  // The counters are recorded for the outlook, never billed; the rest drive the
  // live gauges.
  { key: "solar_kwh", mode: "extra", unit: "kWh", label: "Solar generated" },
  { key: "house_kwh", mode: "extra", unit: "kWh", label: "House used" },
  { key: "battery_in_kwh", mode: "extra", unit: "kWh", label: "Battery charged" },
  { key: "battery_out_kwh", mode: "extra", unit: "kWh", label: "Battery discharged" },
  { key: "solar_kw", mode: "extra", unit: "kW", label: "Solar power",
    defaults: { words: 2, scale: 0.001, signed: true } },
  { key: "battery_kw", mode: "extra", unit: "kW", label: "Battery power",
    defaults: { words: 2, scale: 0.001, signed: true },
    direction: { id: "charge-positive", flag: "charge_is_positive",
                 yes: "Positive = charging", no: "Positive = discharging",
                 hint: "Test it while the battery is charging: if the reading is positive, " +
                       "the first option is right." } },
  { key: "battery_soc_pct", mode: "extra", unit: "%", label: "Battery charge",
    defaults: { words: 1, scale: 0.1, signed: false } },
  { key: "rated_kw", mode: "extra", unit: "kW", label: "Inverter rating",
    defaults: { words: 2, scale: 0.001, signed: false } },
];
const EXTRA_KEYS = REGISTERS.filter((r) => r.mode === "extra").map((r) => r.key);

const MODE_HINTS = {
  counters: "Your inverter's own running totals since it was installed. Each day is "
    + "the difference between two readings, so a reading missed while this was not "
    + "running is still counted.",
  power: "For inverters that report what is flowing right now but keep no running "
    + "total. The energy is added up here instead, from a reading every sampling "
    + "interval. Accurate to within a sampling interval, but nothing is recorded "
    + "while this app is not running.",
};

let scanRows = [];

function banner(kind, text) {
  const el = $("banner");
  el.className = "banner show " + kind;
  el.textContent = text;
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function clearBanner() {
  $("banner").className = "banner";
}

async function getJson(url, options) {
  const res = await fetch(url, options);
  let body = null;
  try {
    body = await res.json();
  } catch (err) {
    throw new Error("The server sent something that was not JSON (HTTP " + res.status + ").");
  }
  if (!res.ok || body.ok === false) throw new Error(body.error || "Request failed.");
  return body;
}

function post(url, payload) {
  return getJson(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

/* --- register sub-forms --- */

function registerFormHtml(spec) {
  const scaleHint = {
    kW: "0.001 if the inverter reports watts, 0.01 if it reports tens of watts.",
    "%": "0.1 if the inverter reports tenths of a percent.",
  }[spec.unit] || "0.01 if the inverter reports hundredths of a kWh.";
  const way = spec.direction;
  const direction = !way ? "" : `
        <div class="field">
          <label for="${spec.key}-${way.id}">Which direction is positive?</label>
          <select id="${spec.key}-${way.id}">
            <option value="true">${way.yes}</option>
            <option value="false">${way.no}</option>
          </select>
          <p class="hint">${way.hint}</p>
        </div>`;
  return `
    <div class="card register-form" data-mode="${spec.mode}"
         style="background:var(--panel-deep);margin-bottom:14px">
      <h2 style="margin-bottom:10px">${spec.label}</h2>
      <div class="row">
        <div class="field">
          <label for="${spec.key}-address">Start address</label>
          <input id="${spec.key}-address" type="number" min="0" max="65535" step="1">
        </div>
        <div class="field">
          <label for="${spec.key}-words">Registers to read</label>
          <select id="${spec.key}-words">
            <option value="1">1 (16-bit)</option>
            <option value="2">2 (32-bit)</option>
            <option value="4">4 (64-bit)</option>
          </select>
        </div>
        <div class="field">
          <label for="${spec.key}-scale">Multiply the raw value by</label>
          <input id="${spec.key}-scale" type="number" step="0.0001">
          <p class="hint">${scaleHint}</p>
        </div>
        <div class="field">
          <label for="${spec.key}-function">Register type</label>
          <select id="${spec.key}-function">
            <option value="holding">Holding (function 3)</option>
            <option value="input">Input (function 4)</option>
          </select>
        </div>
        <div class="field">
          <label for="${spec.key}-signed">Can it go negative?</label>
          <select id="${spec.key}-signed">
            <option value="false">No, always positive</option>
            <option value="true">Yes, signed</option>
          </select>
        </div>${direction}
      </div>
      <div class="controls">
        <button type="button" data-test="${spec.key}">Test this register</button>
        <span class="hint" id="${spec.key}-result"></span>
      </div>
    </div>`;
}


function showFormsForMode() {
  const mode = $("reading-mode").value;
  document.querySelectorAll(".register-form").forEach((card) => {
    card.style.display = card.dataset.mode === mode || card.dataset.mode === "extra" ? "" : "none";
  });
  $("mode-hint").textContent = MODE_HINTS[mode] || "";
}

function readRegisterForm(key) {
  const spec = {
    address: Number($(key + "-address").value),
    words: Number($(key + "-words").value),
    scale: Number($(key + "-scale").value),
    signed: $(key + "-signed").value === "true",
    function: $(key + "-function").value,
  };
  const way = (REGISTERS.find((r) => r.key === key) || {}).direction;
  if (way && $(key + "-" + way.id)) {
    spec[way.flag] = $(key + "-" + way.id).value === "true";
  }
  return spec;
}

function fillRegisterForm(key, spec) {
  // A config saved in the other reading mode may not carry this register yet,
  // and an optional counter may not be set at all.
  if (!spec) {
    if (EXTRA_KEYS.includes(key)) {
      const blank = (REGISTERS.find((r) => r.key === key) || {}).defaults
        || { words: 4, scale: 0.01, signed: false };
      $(key + "-address").value = "";
      $(key + "-words").value = String(blank.words);
      $(key + "-scale").value = blank.scale;
      $(key + "-signed").value = String(blank.signed);
    }
    return;
  }
  $(key + "-address").value = spec.address;
  $(key + "-words").value = String(spec.words);
  $(key + "-scale").value = spec.scale;
  $(key + "-signed").value = String(!!spec.signed);
  $(key + "-function").value = spec.function || "holding";
  const way = (REGISTERS.find((r) => r.key === key) || {}).direction;
  if (way && $(key + "-" + way.id)) {
    $(key + "-" + way.id).value = String(spec[way.flag] !== false);
  }
}

async function testRegister(key) {
  const note = $(key + "-result");
  note.textContent = "Reading...";
  try {
    const result = await post("/api/test-read",
      Object.assign(connectionFields(), readRegisterForm(key)));
    if (!result.ok) {
      note.textContent = result.error;
      return;
    }
    const unit = (REGISTERS.find((r) => r.key === key) || {}).unit || "";
    let text = "Reads " + result.value + " " + unit + " (raw " + result.raw + ")";
    if (key === "battery_kw" && result.value !== 0) {
      const charging = ($(key + "-charge-positive").value === "true") === result.value > 0;
      text += charging ? " - reads as charging." : " - reads as discharging.";
    }
    if (key === "grid_power_kw") {
      // The sign is the thing most likely to be set the wrong way round, so say
      // what the reading means rather than leaving it to be worked out.
      const positive = $(key + "-import-positive").value === "true";
      if (result.value === 0) {
        text += " - nothing flowing either way just now.";
      } else {
        const importing = positive ? result.value > 0 : result.value < 0;
        text += importing ? " - reads as drawing FROM the grid."
                          : " - reads as sending TO the grid.";
      }
    }
    note.textContent = text;
  } catch (err) {
    note.textContent = err.message;
  }
}

function connectionFields() {
  return {
    host: $("host").value.trim(),
    port: Number($("port").value),
    device_id: Number($("device-id").value),
  };
}

/* --- peak windows --- */

function addWindow(win) {
  const row = document.createElement("div");
  row.className = "window-row";
  const checked = (day) => (!win || win.days.includes(day) ? "checked" : "");
  row.innerHTML = `
    <div class="field" style="margin:0">
      <label>Days</label>
      <div class="days">
        ${DAYS.map((day) => `<label><input type="checkbox" value="${day}" ${checked(day)}>${day}</label>`).join("")}
      </div>
    </div>
    <div class="field" style="margin:0">
      <label>From</label><input type="time" class="win-from" value="${win ? win.from : "07:00"}">
    </div>
    <div class="field" style="margin:0">
      <label>To</label><input type="time" class="win-to" value="${win ? win.to : "11:00"}">
    </div>
    <button type="button" class="remove-window">Remove</button>`;
  row.querySelector(".remove-window").addEventListener("click", () => row.remove());
  $("windows").appendChild(row);
}

function readWindows() {
  return Array.from($("windows").querySelectorAll(".window-row")).map((row) => ({
    days: Array.from(row.querySelectorAll('.days input:checked')).map((cb) => cb.value),
    from: row.querySelector(".win-from").value,
    to: row.querySelector(".win-to").value,
  }));
}

/* --- rate changes --- */

const CHANGE_FIELDS = [
  ["change-daily", "Daily charge"],
  ["change-peak-import", "Peak import"],
  ["change-peak-export", "Peak export"],
  ["change-offpeak-import", "Off-peak import"],
  ["change-offpeak-export", "Off-peak export"],
];

function latestRates() {
  // A new change starts from the rates in force now: the last change, or the
  // tariff above if there is none yet. Usually only one or two of them move.
  const rows = $("changes").querySelectorAll(".change-row");
  if (rows.length) return readChange(rows[rows.length - 1]);
  return {
    daily_fixed: Number($("daily-fixed").value),
    rates: {
      peak: { import: Number($("peak-import").value), export: Number($("peak-export").value) },
      offpeak: { import: Number($("offpeak-import").value), export: Number($("offpeak-export").value) },
    },
  };
}

function firstOfNextMonth() {
  const now = new Date();
  const next = new Date(now.getFullYear(), now.getMonth() + 1, 1);
  return next.getFullYear() + "-" + String(next.getMonth() + 1).padStart(2, "0") + "-01";
}

function addChange(change) {
  const start = change || Object.assign({ from: firstOfNextMonth() }, latestRates());
  const values = [start.daily_fixed, start.rates.peak.import, start.rates.peak.export,
                  start.rates.offpeak.import, start.rates.offpeak.export];
  const row = document.createElement("div");
  row.className = "change-row";
  row.innerHTML = `
    <div class="field" style="margin:0">
      <label>From</label><input type="date" class="change-from" aria-label="From" value="${start.from}">
    </div>
    ${CHANGE_FIELDS.map(([name, label], index) => `
    <div class="field" style="margin:0">
      <label>${label}</label>
      <input type="number" step="0.0001" min="0" class="${name}" aria-label="${label}"
             value="${values[index]}">
    </div>`).join("")}
    <button type="button" class="remove-change">Remove</button>`;
  row.querySelector(".remove-change").addEventListener("click", () => row.remove());
  $("changes").appendChild(row);
}

function readChange(row) {
  const value = (name) => Number(row.querySelector("." + name).value);
  return {
    from: row.querySelector(".change-from").value,
    daily_fixed: value("change-daily"),
    rates: {
      peak: { import: value("change-peak-import"), export: value("change-peak-export") },
      offpeak: { import: value("change-offpeak-import"), export: value("change-offpeak-export") },
    },
  };
}

function readChanges() {
  return Array.from($("changes").querySelectorAll(".change-row")).map(readChange);
}

/* --- register finder --- */

function describeMove(move) {
  // Prefer the 32-bit change; fall back to the 16-bit one when the register
  // next door could not be read, rather than showing a bare question mark.
  const delta = move.u32_delta === null ? move.after - move.before : move.u32_delta;
  const sign = delta > 0 ? "+" : "";
  const scope = move.u32_delta === null ? " (16-bit)" : "";
  return sign + delta + scope;
}

function renderScan(rows, moved) {
  const body = $("scan-table").querySelector("tbody");
  body.innerHTML = "";
  const movedBy = new Map((moved || []).map((row) => [row.address, row]));
  rows.forEach((row) => {
    const tr = document.createElement("tr");
    const move = movedBy.get(row.address);
    tr.innerHTML = `
      <td><input type="checkbox" class="scan-pick" value="${row.address}"></td>
      <td>${row.address}</td>
      <td>${row.u16}</td>
      <td>${row.u32 === null ? "-" : row.u32}</td>
      <td>${row.u64 === null ? "-" : row.u64}</td>
      <td>${move ? (move.changed
          ? '<span class="pill moving">' + describeMove(move) + "</span>"
          : '<span class="pill">no</span>') : ""}</td>`;
    body.appendChild(tr);
  });
  $("watch-btn").disabled = rows.length === 0;
  $("tick-all-btn").disabled = rows.length === 0;
}

async function doScan() {
  $("scan-status").textContent = "Scanning, this can take a minute...";
  $("scan-btn").disabled = true;
  try {
    const result = await post("/api/scan", Object.assign(connectionFields(), {
      start: Number($("scan-start").value),
      end: Number($("scan-end").value),
      function: $("scan-function").value,
    }));
    scanRows = result.registers;
    renderScan(scanRows, null);
    $("scan-status").textContent = result.ran_out_of_time
      ? scanRows.length + " readable registers found before the scan ran out of time at "
        + result.reached + ". Scan from " + result.reached + " to carry on."
      : scanRows.length + " readable registers in that range.";
  } catch (err) {
    $("scan-status").textContent = err.message;
  } finally {
    $("scan-btn").disabled = false;
  }
}

async function doWatch() {
  const picked = Array.from(document.querySelectorAll(".scan-pick:checked")).map((cb) => Number(cb.value));
  if (!picked.length) {
    $("scan-status").textContent = "Tick some registers first.";
    return;
  }
  const seconds = Number($("watch-seconds").value);
  // Reading them twice takes real time on top of the wait, and with a hundred
  // or more ticked that dominates - say so, or it looks like it has hung.
  const estimate = Math.round(seconds + picked.length * 0.3);
  $("scan-status").textContent = "Watching " + picked.length + " registers - about "
    + estimate + "s, including reading them before and after.";
  $("watch-btn").disabled = true;
  try {
    const result = await post("/api/watch", Object.assign(connectionFields(), {
      addresses: picked,
      seconds,
      function: $("scan-function").value,
    }));
    renderScan(scanRows, result.registers);
    const movers = result.registers.filter((row) => row.changed);
    $("scan-status").textContent = movers.length
      ? movers.length + " moved: " + movers.map((row) => row.address).join(", ")
      : "Nothing moved in that time. Try a longer watch, or a time when you are importing or exporting.";
  } catch (err) {
    $("scan-status").textContent = err.message;
  } finally {
    $("watch-btn").disabled = false;
  }
}

async function forgetSamples() {
  if (!window.confirm(
      "Save your settings, then delete every stored reading?\n\n" +
      "The settings on this page are saved first - otherwise the sampler carries on " +
      "with the old registers and puts a fresh bad reading straight back into the " +
      "empty table.\n\nA backup is written into the data folder before anything is " +
      "deleted, and checked, so this can be undone by hand.")) {
    return;
  }
  $("forget-status").textContent = "Saving settings...";
  try {
    // Clearing without saving is close to useless: within one sampling interval
    // the old register map writes another bad reading into the empty table.
    await post("/api/config", collectForm());
    $("forget-status").textContent = "Backing up, then clearing...";
    const result = await post("/api/forget-samples", {});
    $("forget-status").textContent = result.deleted
      ? "Cleared " + result.deleted + " readings. Backup: " + result.backup
      : "There were no stored readings to clear.";
  } catch (err) {
    $("forget-status").textContent = err.message;
  }
}

/* --- finding the energy counters --- */

let identified = null;

async function checkIdentification() {
  $("identify-status").textContent = "Checking...";
  const body = $("identify-table").querySelector("tbody");
  try {
    const result = await getJson("/api/identify-counters");
    identified = result;
    body.innerHTML = "";
    result.candidates.forEach((c) => {
      const row = document.createElement("tr");
      const tag = c.address === result.import_address ? "GRID IMPORT"
        : (c.address === result.export_address ? "GRID EXPORT" : "");
      row.innerHTML = `
        <td>${c.address}</td>
        <td>${c.latest.toFixed(2)}</td>
        <td>${c.moved_kwh.toFixed(4)}</td>
        <td>${c.moved_while_importing_kwh.toFixed(4)}</td>
        <td>${c.moved_while_exporting_kwh.toFixed(4)}</td>
        <td>${tag ? '<span class="pill moving">' + tag + "</span>" : ""}</td>`;
      body.appendChild(row);
    });
    const seen = "Seen so far: " + result.imported_kwh.toFixed(3) + " kWh in, "
      + result.exported_kwh.toFixed(3) + " kWh out, over " + result.logged_rows
      + " recorded readings. ";
    $("identify-status").textContent = seen + result.reason;
    $("apply-counters-btn").disabled = !result.ready;
  } catch (err) {
    $("identify-status").textContent = err.message;
    $("apply-counters-btn").disabled = true;
  }
}

function applyIdentifiedCounters() {
  if (!identified || !identified.ready) return;
  const learn = readLearnForm();
  const shape = { words: learn.words, scale: learn.scale,
                  signed: false, function: "holding" };
  fillRegisterForm("grid_import_kwh",
                   Object.assign({ address: identified.import_address }, shape));
  fillRegisterForm("grid_export_kwh",
                   Object.assign({ address: identified.export_address }, shape));
  $("reading-mode").value = "counters";
  $("learn-enabled").value = "false";
  showFormsForMode();
  banner("ok", "Filled in register " + identified.import_address + " for import and "
    + identified.export_address + " for export, and switched to counter mode. "
    + "Press Save to keep it.");
}

function readLearnForm() {
  return {
    enabled: $("learn-enabled").value === "true",
    address: Number($("learn-address").value),
    count: Number($("learn-count").value),
    words: Number($("learn-words").value),
    scale: Number($("learn-scale").value),
  };
}

/* --- load and save --- */

function fillForm(cfg) {
  $("retailer-name").value = cfg.retailer.name;
  $("currency-symbol").value = cfg.retailer.currency_symbol;
  $("cycle-start-day").value = cfg.billing.cycle_start_day;
  $("latitude").value = cfg.location ? cfg.location.latitude : "";
  $("longitude").value = cfg.location ? cfg.location.longitude : "";

  $("host").value = cfg.inverter.host;
  $("port").value = cfg.inverter.port;
  $("device-id").value = cfg.inverter.device_id;
  $("reading-mode").value = cfg.inverter.reading_mode || "counters";
  const learn = cfg.inverter.learn_counters || {};
  $("learn-enabled").value = String(!!learn.enabled);
  $("learn-address").value = learn.address || 30200;
  $("learn-count").value = learn.count || 40;
  $("learn-words").value = String(learn.words || 4);
  $("learn-scale").value = learn.scale || 0.01;
  REGISTERS.forEach((spec) => fillRegisterForm(spec.key, cfg.inverter.registers[spec.key]));
  showFormsForMode();

  $("daily-fixed").value = cfg.tariff.daily_fixed;
  $("gst-included").value = String(!!cfg.tariff.gst_included);
  $("peak-import").value = cfg.tariff.rates.peak.import;
  $("peak-export").value = cfg.tariff.rates.peak.export;
  $("offpeak-import").value = cfg.tariff.rates.offpeak.import;
  $("offpeak-export").value = cfg.tariff.rates.offpeak.export;

  $("windows").innerHTML = "";
  cfg.tariff.peak_windows.forEach(addWindow);
  $("changes").innerHTML = "";
  (cfg.tariff_changes || []).forEach(addChange);

  $("interval-seconds").value = cfg.sampling.interval_seconds;
  $("max-kw").value = cfg.sampling.max_kw;
  $("poll-seconds").value = cfg.ui.poll_seconds;

  $("scan-start").value = Math.max(cfg.inverter.registers.grid_import_kwh.address - 100, 0);
  $("scan-end").value = cfg.inverter.registers.grid_import_kwh.address + 200;
}

function readExtras() {
  // Only the optional counters with an address; an empty one is not recorded.
  const found = {};
  EXTRA_KEYS.forEach((key) => {
    if ($(key + "-address").value.trim() !== "") found[key] = readRegisterForm(key);
  });
  return found;
}

function readLocation() {
  const latitude = $("latitude").value.trim();
  const longitude = $("longitude").value.trim();
  if (latitude === "" && longitude === "") return null;
  // Sent as typed; the server says which half is missing if one is.
  return { latitude: latitude === "" ? null : Number(latitude),
           longitude: longitude === "" ? null : Number(longitude) };
}

function collectForm() {
  return {
    retailer: {
      name: $("retailer-name").value,
      currency_symbol: $("currency-symbol").value,
    },
    inverter: Object.assign(connectionFields(), {
      reading_mode: $("reading-mode").value,
      learn_counters: readLearnForm(),
      // Every register is sent whichever mode is selected, so switching modes
      // does not throw away addresses that were already worked out.
      registers: Object.assign({
        grid_import_kwh: readRegisterForm("grid_import_kwh"),
        grid_export_kwh: readRegisterForm("grid_export_kwh"),
        grid_power_kw: readRegisterForm("grid_power_kw"),
      }, readExtras()),
    }),
    location: readLocation(),
    tariff: {
      gst_included: $("gst-included").value === "true",
      daily_fixed: Number($("daily-fixed").value),
      rates: {
        peak: { import: Number($("peak-import").value), export: Number($("peak-export").value) },
        offpeak: { import: Number($("offpeak-import").value), export: Number($("offpeak-export").value) },
      },
      peak_windows: readWindows(),
    },
    tariff_changes: readChanges(),
    billing: { cycle_start_day: Number($("cycle-start-day").value) },
    sampling: {
      interval_seconds: Number($("interval-seconds").value),
      max_kw: Number($("max-kw").value),
    },
    ui: { poll_seconds: Number($("poll-seconds").value) },
  };
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function foundCountersText(found) {
  // "2026-10-03T06:32" -> "3 Oct at 6:32am". Built by hand so it reads the
  // same in every browser.
  const [datePart, timePart] = found.at.split("T");
  const [, month, day] = datePart.split("-").map(Number);
  let [hour, minute] = timePart.split(":").map(Number);
  const suffix = hour < 12 ? "am" : "pm";
  hour = hour % 12 || 12;
  const when = day + " " + MONTHS[month - 1] + " at " + hour + ":" +
    String(minute).padStart(2, "0") + suffix;
  if (found.import_address === null || found.export_address === null) {
    return "Found automatically on " + when + ".";
  }
  return "Found automatically on " + when + ": " + found.import_address +
    " is grid import, " + found.export_address + " is grid export.";
}

async function load() {
  const body = await getJson("/api/config");
  fillForm(body.config);
  $("found-counters").textContent = body.found_counters
    ? foundCountersText(body.found_counters) : "";
  if (!body.configured) {
    banner("warn", body.error
      ? "Saved settings could not be used: " + body.error + " The example values are shown below."
      : "Nothing is set up yet. Fill these in and press Save - the example values are a starting point.");
  } else {
    clearBanner();
  }
}

async function save() {
  $("save-status").textContent = "Saving...";
  $("save-btn").disabled = true;
  try {
    await post("/api/config", collectForm());
    $("save-status").textContent = "";
    banner("ok", "Saved. The dashboard is now using these settings.");
  } catch (err) {
    $("save-status").textContent = "";
    banner("error", "Not saved: " + err.message);
  } finally {
    $("save-btn").disabled = false;
  }
}

function start() {
  $("register-forms").innerHTML = REGISTERS.map(registerFormHtml).join("");
  $("register-forms").addEventListener("click", (event) => {
    const key = event.target.getAttribute("data-test");
    if (key) testRegister(key);
  });
  $("reading-mode").addEventListener("change", showFormsForMode);
  $("add-window").addEventListener("click", () => addWindow(null));
  $("add-change").addEventListener("click", () => addChange(null));
  $("scan-btn").addEventListener("click", doScan);
  $("watch-btn").addEventListener("click", doWatch);
  $("tick-all-btn").addEventListener("click", () => {
    document.querySelectorAll(".scan-pick").forEach((cb) => { cb.checked = true; });
  });
  $("identify-btn").addEventListener("click", checkIdentification);
  $("apply-counters-btn").addEventListener("click", applyIdentifiedCounters);
  $("forget-log-btn").addEventListener("click", async () => {
    $("identify-status").textContent = "Clearing the recording...";
    try {
      await post("/api/forget-counter-log", {});
      $("identify-table").querySelector("tbody").innerHTML = "";
      $("identify-status").textContent = "Cleared. It starts watching again from now.";
    } catch (err) {
      $("identify-status").textContent = err.message;
    }
  });
  $("forget-btn").addEventListener("click", forgetSamples);
  $("save-btn").addEventListener("click", save);
  $("reset-btn").addEventListener("click", () => load().catch((err) => banner("error", err.message)));
  load().catch((err) => banner("error", "Could not load settings: " + err.message));
}

start();
