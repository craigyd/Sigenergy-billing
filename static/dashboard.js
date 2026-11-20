/* Dashboard: live cycle total on top, daily bars underneath.
   All fetches are relative, so this page works from any device on the network. */

let chart = null;
let currency = "$";
let lastDays = [];
// Remembered so the Dollars/kWh toggle cannot redraw a chart that refreshDaily
// deliberately refused to draw.
let lastImplausibleDays = 0;

const $ = (id) => document.getElementById(id);

function money(value) {
  const sign = value < 0 ? "-" : "";
  return sign + currency + Math.abs(value).toFixed(2);
}

function showBanner(kind, text) {
  const banner = $("banner");
  banner.className = "banner show " + kind;
  banner.textContent = text;
}

function clearBanner() {
  $("banner").className = "banner";
}

function setBadge(kind, text) {
  const badge = $("status-badge");
  badge.className = "badge " + kind;
  badge.textContent = text;
}

async function getJson(url, options) {
  const res = await fetch(url, options);
  let body = null;
  try {
    body = await res.json();
  } catch (err) {
    throw new Error("The server sent something that was not JSON (HTTP " + res.status + ").");
  }
  if (!res.ok || body.ok === false) {
    const error = new Error(body.error || "Request failed (HTTP " + res.status + ").");
    error.status = res.status;
    throw error;
  }
  return body;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function shortDate(iso) {
  // "2026-10-05" -> "5 Oct". Built by hand rather than toLocaleDateString,
  // which gives "5 Sept" in some browsers and "Oct 5" in others.
  const [, month, day] = iso.split("-").map(Number);
  return day + " " + MONTHS[month - 1];
}

function showProjection(projection, trustworthy) {
  const line = $("projection");
  const detail = $("projection-detail");
  if (!trustworthy) {
    line.textContent = "";
    detail.textContent = "";
    return;
  }
  if (!projection) {
    // The first day of a cycle has no finished day to average yet.
    line.textContent = "Estimated monthly bill: from tomorrow";
    detail.textContent = "";
    return;
  }
  // Plain text, same as the line above - the word "credit" says which way it goes.
  const owing = projection.net >= 0;
  line.textContent = "Estimated monthly bill: " + currency +
    Math.abs(projection.net).toFixed(2) + (owing ? "" : " credit");
  const perDay = currency + Math.abs(projection.daily_average).toFixed(2) +
    (projection.daily_average < 0 ? " credit" : "");
  detail.textContent = "Based on " + perDay + " a day over " + projection.days_used +
    (projection.days_used === 1 ? " day" : " days");
}

function liveText(status) {
  // Read straight from the inverter on this network, so it keeps working when
  // the vendor's cloud and app do not - which is when it is needed.
  if (!status || status.state === "waiting") return { kind: "", text: "" };
  if (status.state !== "ok") {
    const minutes = Math.round(status.age_seconds / 60);
    return { kind: "down", text: "Offline " + (minutes < 60 ? minutes + " min"
      : Math.round(minutes / 60) + " h") };
  }
  const kw = status.power_kw;
  if (kw === null || kw === undefined) return { kind: "ok", text: "Online" };
  if (Math.abs(kw) < 0.05) return { kind: "ok", text: "Grid idle" };
  return { kind: "ok", text: (kw > 0 ? "Importing " : "Exporting ") +
    Math.abs(kw).toFixed(1) + " kW" };
}

function showLive(status) {
  const shown = liveText(status);
  const element = $("live-status");
  element.className = "live " + shown.kind;
  element.textContent = shown.text;
}

function showPeriodTotal(totals) {
  // The chart's own total, for whichever period is picked - so a past cycle can
  // be read straight off against its invoice. Only the days that have readings
  // count, the same as the bill the totals come from.
  const line = $("period-total");
  const detail = $("period-total-detail");
  if (!totals.days || totals.implausible_days > 0) {
    line.textContent = "";
    detail.textContent = "";
    return;
  }
  const first = shortDate(totals.first_day);
  const last = shortDate(totals.last_day);
  line.textContent = "Total, " + (first === last ? first : first + " to " + last) + ": " +
    currency + Math.abs(totals.net).toFixed(2) + (totals.net < 0 ? " credit" : "");
  detail.textContent = totals.import_kwh.toFixed(1) + " kWh in, " +
    totals.export_kwh.toFixed(1) + " kWh out";
}

function cycleName(start, end) {
  // "Nov 2026" when cycles are calendar months, "25 Sep to 24 Oct" otherwise.
  const [year, month, day] = start.split("-").map(Number);
  if (day === 1) return MONTHS[month - 1] + " " + year;
  return shortDate(start) + " to " + shortDate(end);
}

function sinceText(allTime, thisYear) {
  // The running total since the first reading, under the cycle's own figures.
  if (!allTime || !allTime.days || allTime.implausible_days > 0) return "";
  const year = Number(allTime.first_day.slice(0, 4));
  const since = shortDate(allTime.first_day) + (year === thisYear ? "" : " " + year);
  return "Since " + since + ": " + currency + Math.abs(allTime.net).toFixed(2) +
    (allTime.net < 0 ? " credit" : "");
}

function periodOptions(history) {
  // Every billing cycle with readings, newest first, then the whole history.
  // The newest is the one running now, listed even before its first reading,
  // and is "current" rather than its date, so a page left open across the end
  // of a month moves on to the new one by itself.
  const newestFirst = history.cycles.slice().reverse();
  const options = newestFirst
    .filter((c, index) => index === 0 || c.days > 0)
    .map((c, index) => ({ value: index === 0 ? "current" : c.start,
                          text: cycleName(c.start, c.end) }));
  if (!options.length) options.push({ value: "current", text: "This cycle" });
  if (history.cycle_start_day !== 1) {
    options.push({ value: "month", text: "This calendar month" });
    options.push({ value: "last-month", text: "Last calendar month" });
  }
  options.push({ value: "all", text: "All time" });
  return options;
}

/* --- live card --- */

async function refreshLive() {
  try {
    const data = await getJson("/api/live");
    currency = data.currency_symbol || "$";
    document.title = data.retailer + " Usage";
    $("page-title").textContent = data.retailer + " Usage";

    showLive(data.status);
    const totals = data.totals;
    const display = $("bill-display");
    const credit = totals.net < 0;
    // Readings that cannot be real must not be shown as a bill. A number on the
    // screen is read as the answer no matter what the caption underneath says.
    const trustworthy = totals.implausible_days === 0;

    if (trustworthy) {
      display.className = "bill-amount " + (credit ? "credit" : "payable");
      display.textContent = (credit ? "-" : "") + currency + Math.abs(totals.net).toFixed(2);
      // What has actually happened so far - the estimate is the line below.
      const upTo = data.today ? data.today.day : data.cycle.end;
      $("bill-subtext").textContent =
        (credit ? "Credit so far" : "Owing so far") +
        ", " + shortDate(data.cycle.start) + " to " + shortDate(upTo) +
        (totals.days_without_data
          ? " (" + totals.days_without_data + " day(s) not recorded)"
          : "");
    } else {
      display.className = "bill-amount";
      display.textContent = "--";
      $("bill-subtext").textContent =
        "No bill shown while the readings look wrong - see above.";
    }
    showProjection(trustworthy ? data.projection : undefined, trustworthy);

    const kwh = (value) => (trustworthy ? value.toFixed(1) + " kWh" : "--");
    const cash = (value) => (trustworthy ? money(value) : "--");

    $("import-kwh").textContent = kwh(totals.import_kwh);
    $("import-cost").textContent = trustworthy ? "+" + money(totals.import_cost) : "";
    $("export-kwh").textContent = kwh(totals.export_kwh);
    $("export-credit").textContent = trustworthy ? "-" + money(totals.export_credit) : "";
    $("fixed-total").textContent = money(totals.fixed_charge);
    $("cycle-days").textContent = totals.days + (totals.days === 1 ? " day" : " days") + " so far";

    if (data.today) {
      $("today-net").textContent = cash(data.today.net);
      $("today-detail").textContent = trustworthy
        ? data.today.import_kwh.toFixed(1) + " in / " + data.today.export_kwh.toFixed(1) + " out"
        : "";
    }

    const reading = data.reading;
    if (reading.import_total_kwh === null) {
      $("counters").textContent = "none yet";
    } else if (reading.reading_mode === "power") {
      // In this mode the totals are this app's own running count, not something
      // the inverter reports, so showing them as meter readings would mislead.
      const flow = reading.power_kw === null ? "unknown"
        : (reading.power_kw > 0 ? reading.power_kw.toFixed(2) + " kW from the grid"
          : (reading.power_kw < 0 ? Math.abs(reading.power_kw).toFixed(2) + " kW to the grid"
            : "nothing flowing"));
      $("counters").textContent = "right now " + flow + " (added up here, not a meter total)";
    } else {
      $("counters").textContent = reading.import_total_kwh.toFixed(2) + " in / "
        + reading.export_total_kwh.toFixed(2) + " out (lifetime)";
    }
    $("last-time").textContent = reading.at ? reading.at.replace("T", " ") : "never";
    $("sample-count").textContent = reading.samples_stored;

    // The banner is for problems only. What the app worked out about the
    // registers is shown on Settings, where it explains the register boxes.
    const sampler = data.sampler;
    if (sampler.last_error) {
      setBadge("problem", "METER ERROR");
      showBanner("error", "Last meter read failed: " + sampler.last_error +
        (sampler.consecutive_failures > 1 ? " (" + sampler.consecutive_failures + " in a row)" : ""));
    } else if (totals.implausible_days > 0) {
      setBadge("problem", "CHECK REGISTERS");
      showBanner("error",
        "These readings imply more power than any house uses, on " +
        totals.implausible_days + (totals.implausible_days === 1 ? " day" : " days") +
        ". The registers are almost certainly not the grid kWh totals - a clock or a " +
        "serial number reads as a number too. Open Settings and use Find my registers. " +
        "The figures below are not a real bill until that is sorted.");
    } else if (reading.samples_stored === 0) {
      setBadge("problem", "NO DATA YET");
      showBanner("warn", "No readings stored yet. The first one arrives within a minute of starting.");
    } else {
      setBadge(credit ? "credit" : "payable", credit ? "NET CREDIT" : "NET PAYABLE");
      clearBanner();
    }
  } catch (err) {
    // Nothing answered, so nothing is known about the inverter either.
    showLive(undefined);
    setBadge("problem", err.status === 409 ? "NOT SET UP" : "OFFLINE");
    if (err.status === 409) {
      showBanner("warn", err.message + " Open Settings to finish setting this up.");
    } else {
      showBanner("error", "Cannot reach the dashboard server: " + err.message);
    }
  }
}

/* --- daily chart --- */

function buildChart(days, mode) {
  const labels = days.map((d) => d.label);
  const isMoney = mode === "money";
  const per = days.length && days[0].days !== undefined ? "month" : "day";

  const upper = isMoney
    ? days.map((d) => +(d.import_cost + d.fixed_charge).toFixed(2))
    : days.map((d) => d.import_kwh);
  const lower = isMoney
    ? days.map((d) => -d.export_credit)
    : days.map((d) => -d.export_kwh);
  const net = days.map((d) => (isMoney ? d.net : d.import_kwh - d.export_kwh));
  // A day with no readings was not free - nothing is known about it. Leave it
  // empty rather than drawing it at zero, which reads as a day that cost nothing.
  days.forEach((d, index) => {
    if (d.no_data) upper[index] = lower[index] = net[index] = null;
  });

  const data = {
    labels,
    datasets: [
      {
        label: isMoney ? "Cost (import + daily charge)" : "Imported kWh",
        data: upper,
        backgroundColor: "rgba(244, 63, 94, 0.65)",
        borderColor: "#f43f5e",
        borderWidth: 1,
        stack: "flow",
      },
      {
        label: isMoney ? "Credit (export)" : "Exported kWh",
        data: lower,
        backgroundColor: "rgba(16, 185, 129, 0.65)",
        borderColor: "#10b981",
        borderWidth: 1,
        stack: "flow",
      },
      {
        type: "line",
        label: isMoney ? "Net for the " + per : "Net kWh",
        data: net,
        borderColor: "#38bdf8",
        backgroundColor: "#38bdf8",
        borderWidth: 2,
        pointRadius: 3,
        tension: 0.2,
      },
    ],
  };

  const options = {
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    scales: {
      x: { stacked: true, grid: { color: "#1e293b" }, ticks: { color: "#94a3b8" } },
      y: {
        stacked: true,
        grid: { color: "#1e293b" },
        ticks: {
          color: "#94a3b8",
          callback: (value) => (isMoney ? currency + value : value + " kWh"),
        },
      },
    },
    plugins: {
      legend: { labels: { color: "#cbd5e1", boxWidth: 12 } },
      tooltip: {
        callbacks: {
          label: (ctx) => {
            const value = ctx.parsed.y;
            const text = isMoney ? money(value) : value.toFixed(2) + " kWh";
            return ctx.dataset.label + ": " + text;
          },
          afterBody: (items) => {
            const day = lastDays[items[0].dataIndex];
            if (!day) return "";
            if (day.days !== undefined) {
              return day.days + (day.days === 1 ? " day" : " days") + " recorded";
            }
            const lines = [
              "Peak in: " + day.peak_import_kwh.toFixed(2) + " kWh",
              "Off-peak in: " + day.offpeak_import_kwh.toFixed(2) + " kWh",
            ];
            if (day.estimated) lines.push("Part of this day was estimated.");
            return lines;
          },
        },
      },
    },
  };

  if (chart) chart.destroy();
  chart = new Chart($("daily-chart").getContext("2d"), { type: "bar", data, options });
}

function tableCells(name, figures) {
  return [
    name,
    figures.import_kwh.toFixed(2),
    figures.export_kwh.toFixed(2),
    money(figures.import_cost),
    money(figures.export_credit),
    money(figures.fixed_charge),
    money(figures.net),
  ];
}

function tableRow(cells, net) {
  const row = document.createElement("tr");
  cells.forEach((text, index) => {
    const cell = document.createElement("td");
    cell.textContent = text;
    if (index === 6) cell.className = net < 0 ? "net-credit" : "net-payable";
    row.appendChild(cell);
  });
  return row;
}

function buildTable(days, totals) {
  const body = $("daily-table").querySelector("tbody");
  body.innerHTML = "";
  days.forEach((day) => {
    if (day.no_data && day.days !== undefined) return;   // a month with nothing in it
    const row = tableRow(tableCells(day.name, day), day.net);
    if (day.estimated) row.className = "partial";
    body.appendChild(row);
  });
  // The total row: what the period came to, and what exporting earned in it.
  const foot = $("daily-table").querySelector("tfoot");
  foot.innerHTML = "";
  if (totals && totals.days) foot.appendChild(tableRow(tableCells("Total", totals), totals.net));
}

function dayRows(days) {
  return days.map((d) => Object.assign({}, d, {
    label: d.weekday + " " + d.day.slice(8),
    name: d.weekday + " " + d.day,
  }));
}

function cycleRows(cycles) {
  return cycles.map((c) => Object.assign({}, c, {
    label: cycleName(c.start, c.end),
    name: cycleName(c.start, c.end),
    no_data: c.days === 0,
    estimated: false,
  }));
}

/* --- history: every cycle, and the running total --- */

let lastHistory = null;
let lastOptionsKey = "";

function fillPeriods(history) {
  const select = $("cycle-select");
  const options = periodOptions(history);
  const key = JSON.stringify(options);
  if (key === lastOptionsKey) return;     // rebuilding would close an open list
  lastOptionsKey = key;
  const chosen = select.value;
  select.innerHTML = "";
  options.forEach((option) => {
    const element = document.createElement("option");
    element.value = option.value;
    element.textContent = option.text;
    select.appendChild(element);
  });
  select.value = options.some((o) => o.value === chosen) ? chosen : "current";
}

async function refreshHistory() {
  try {
    const history = await getJson("/api/history");
    currency = history.currency_symbol || currency;
    lastHistory = history;
    fillPeriods(history);
    $("all-time").textContent = sinceText(history.all_time, new Date().getFullYear());
  } catch (err) {
    // The rest of the page does not depend on it; the live call reports problems.
    $("all-time").textContent = "";
  }
}

function showAllTime(history) {
  const rows = cycleRows(history.cycles);
  const totals = history.all_time;
  lastDays = rows;
  $("chart-title").textContent = "Monthly breakdown";
  $("table-summary").textContent = "Month by month";
  $("table-period").textContent = "Month";
  $("table-footnote").hidden = true;
  showPeriodTotal(totals);
  lastImplausibleDays = totals.implausible_days;
  buildTable(rows, totals);
  if (lastImplausibleDays > 0) {
    if (chart) { chart.destroy(); chart = null; }
    $("chart-note").textContent =
      "No chart while the readings look wrong. Fix the registers in Settings first.";
    return;
  }
  buildChart(rows, $("chart-mode").value);
  $("chart-note").textContent = "";
}

async function refreshDaily() {
  const cycle = $("cycle-select").value;
  try {
    if (cycle === "all") {
      if (!lastHistory) throw new Error("the history has not loaded");
      showAllTime(lastHistory);
      return;
    }
    const data = await getJson("/api/daily?cycle=" + encodeURIComponent(cycle));
    currency = data.currency_symbol || currency;
    const rows = dayRows(data.days);
    lastDays = rows;
    $("chart-title").textContent = "Daily breakdown, " + data.cycle.start + " to " + data.cycle.end;
    $("table-summary").textContent = "Day by day";
    $("table-period").textContent = "Day";
    $("table-footnote").hidden = false;
    showPeriodTotal(data.totals);

    lastImplausibleDays = data.totals.implausible_days;
    if (lastImplausibleDays > 0) {
      if (chart) { chart.destroy(); chart = null; }
      $("chart-note").textContent =
        "No chart while the readings look wrong - a day of impossible numbers would " +
        "flatten every real day into the axis. Fix the registers in Settings first.";
      buildTable(rows, data.totals);
      return;
    }

    buildChart(rows, $("chart-mode").value);
    buildTable(rows, data.totals);

    const estimated = data.days.filter((d) => d.estimated).length;
    const empty = data.totals.days_without_data;
    const notes = [];
    if (empty) notes.push(empty + (empty === 1 ? " day has" : " days have") +
      " no readings at all - the dashboard was not running then, so those days are " +
      "left out of the totals rather than billed as standing charges.");
    if (estimated) notes.push(estimated + (estimated === 1 ? " day is" : " days are") +
      " partly estimated across a gap in readings.");
    $("chart-note").textContent = notes.join(" ");
  } catch (err) {
    $("chart-note").textContent = "Cannot load the daily breakdown: " + err.message;
    $("period-total").textContent = "";
    $("period-total-detail").textContent = "";
    if (chart) { chart.destroy(); chart = null; }
  }
}

async function start() {
  $("cycle-select").addEventListener("change", refreshDaily);
  $("chart-mode").addEventListener("change", () => {
    if (lastImplausibleDays > 0) return;
    buildChart(lastDays, $("chart-mode").value);
  });

  let pollSeconds = 5;
  try {
    const cfg = await getJson("/api/config");
    if (cfg.configured) pollSeconds = cfg.config.ui.poll_seconds || 5;
  } catch (err) {
    /* falls back to 5s; the live call reports the real problem */
  }

  await refreshLive();
  await refreshHistory();
  await refreshDaily();
  setInterval(refreshLive, pollSeconds * 1000);
  // The daily chart and the history change far more slowly than the live figure.
  setInterval(async () => {
    await refreshHistory();
    await refreshDaily();
  }, Math.max(pollSeconds * 12, 60) * 1000);
}

start();
