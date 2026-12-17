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

// Energy crossing the meter at the peak rate: up while selling, down while buying.
const PEAK_FLOW = {
  "export": { kind: "export", label: "Peak export" },
  "import": { kind: "import", label: "Peak import" },
};

function showPeakFlow(flow) {
  const element = $("peak-flow");
  const shown = PEAK_FLOW[flow];
  element.hidden = !shown;
  if (!shown) return;
  element.className = "peak-flow " + shown.kind;
  element.setAttribute("aria-label", shown.label);
  element.title = shown.label;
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

/* --- the bill: the month's path, and costs against credit --- */

function dayIndex(start, iso) {
  const at = (s) => Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10));
  return Math.round((at(iso) - at(start)) / 86400000);
}

function pathModel(days, projection, start, end, today, dayFraction) {
  // The running total through the cycle, one point at the end of each day, and
  // today's point as far into today as it is. It starts at the first day with
  // readings: before that nothing is known, and a flat line would claim $0.
  const length = dayIndex(start, end) + 1;
  const first = days.findIndex((d) => !d.no_data);
  if (first === -1) return null;
  let running = 0;
  const points = [{ x: dayIndex(start, days[first].day), v: 0 }];
  days.slice(first).forEach((d) => {
    running += d.no_data ? 0 : d.net;
    const x = dayIndex(start, d.day) + (d.day === today ? dayFraction : 1);
    points.push({ x, v: +running.toFixed(2) });
  });
  const now = points[points.length - 1];
  const ahead = projection ? { x: length, v: projection.net } : null;
  // The line starts at zero, so zero is always on the scale.
  const values = points.map((p) => p.v).concat(ahead ? [ahead.v] : []);
  return { length, points, now, ahead,
           top: Math.max(...values), bottom: Math.min(...values) };
}

function monthPathHtml(model, start, end) {
  // Drawn stretched to the box; the dot and words are laid over it in HTML so
  // they stay round and readable at any width. Cost above zero, credit below,
  // as on the chart further down.
  const span = model.top - model.bottom || 1;
  const x = (i) => (1000 * i) / model.length;
  const y = (v) => 24 + (252 * (model.top - v)) / span;
  const zero = y(0);
  const line = model.points.map((p) => x(p.x).toFixed(1) + "," + y(p.v).toFixed(1)).join(" ");
  const first = model.points[0], now = model.now;
  const area = `M${x(first.x).toFixed(1)},${zero.toFixed(1)} L${line.replace(/ /g, " L")} ` +
               `L${x(now.x).toFixed(1)},${zero.toFixed(1)} Z`;
  const pct = (px, py) => `left:${(px / 10).toFixed(2)}%;top:${(py / 3).toFixed(2)}%`;
  const parts = [`<div class="mp-plot"><svg viewBox="0 0 1000 300" preserveAspectRatio="none" aria-hidden="true">
    <defs>
      <clipPath id="mp-cost"><rect x="0" y="0" width="1000" height="${zero.toFixed(1)}"/></clipPath>
      <clipPath id="mp-credit"><rect x="0" y="${zero.toFixed(1)}" width="1000" height="300"/></clipPath>
      <linearGradient id="mp-stroke" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="0" y2="300">
        <stop offset="${(zero / 300).toFixed(3)}" stop-color="#fb7185"/>
        <stop offset="${(zero / 300).toFixed(3)}" stop-color="#34d399"/>
      </linearGradient>
      <linearGradient id="mp-glow" gradientUnits="userSpaceOnUse" x1="0" y1="${zero.toFixed(1)}" x2="0" y2="300">
        <stop offset="0" stop-color="#10b981" stop-opacity="0.05"/>
        <stop offset="1" stop-color="#10b981" stop-opacity="0.35"/>
      </linearGradient>
    </defs>
    <line class="mp-zero" x1="0" x2="1000" y1="${zero.toFixed(1)}" y2="${zero.toFixed(1)}"/>
    <path d="${area}" clip-path="url(#mp-credit)" fill="url(#mp-glow)"/>
    <path d="${area}" clip-path="url(#mp-cost)" fill="rgba(244, 63, 94, 0.18)"/>`];
  if (model.ahead) {
    parts.push(`<line class="mp-ahead" x1="${x(now.x).toFixed(1)}" y1="${y(now.v).toFixed(1)}"
      x2="${x(model.ahead.x).toFixed(1)}" y2="${y(model.ahead.v).toFixed(1)}"/>`);
  }
  parts.push(`<polyline class="mp-line" points="${line}"/></svg>`);
  parts.push(`<span class="mp-label mp-zero-label" style="top:${(zero / 3).toFixed(2)}%">${currency}0</span>`);
  parts.push(`<span class="mp-dot ${now.v < 0 ? "credit" : "payable"}" style="${pct(x(now.x), y(now.v))}"></span>`);
  if (model.ahead) {
    const kind = model.ahead.v < 0 ? "credit" : "payable";
    parts.push(`<span class="mp-end ${kind}" style="${pct(1000, y(model.ahead.v))}"></span>`);
    parts.push(`<span class="mp-label mp-end-label ${kind}" style="top:${(y(model.ahead.v) / 3).toFixed(2)}%">` +
               `${amount(model.ahead.v)}</span>`);
  }
  parts.push(`</div><span class="mp-label mp-start">${shortDate(start)}</span>`);
  parts.push(`<span class="mp-label mp-finish">${shortDate(end)}</span>`);
  return parts.join("");
}

function ledgerModel(totals) {
  // Costs (import and daily charges) against credit (export), on one scale. The
  // longer bar's lead over the shorter one is the net for the cycle.
  const costs = totals.import_cost + totals.fixed_charge;
  const credit = totals.export_credit;
  const scale = Math.max(costs, credit) || 1;
  const pct = (value) => +((100 * value) / scale).toFixed(2);
  let surplus = null;
  if (credit > costs) surplus = { side: "credit", from: pct(costs), to: 100 };
  if (costs > credit) surplus = { side: "costs", from: pct(credit), to: 100 };
  return { costs: +costs.toFixed(2), credit: +credit.toFixed(2),
           importPct: pct(totals.import_cost), dailyPct: pct(totals.fixed_charge),
           exportPct: pct(credit), surplus };
}

function showLedger(totals, trustworthy) {
  const model = trustworthy ? ledgerModel(totals) : null;
  const width = (id, value) => { $(id).style.width = (model ? value : 0) + "%"; };
  width("seg-import", model && model.importPct);
  width("seg-daily", model && model.dailyPct);
  width("seg-export", model && model.exportPct);
  ["costs", "credit"].forEach((side) => {
    const element = $("surplus-" + side);
    const lead = model && model.surplus && model.surplus.side === side ? model.surplus : null;
    element.style.left = (lead ? lead.from : 0) + "%";
    element.style.width = (lead ? lead.to - lead.from : 0) + "%";
    element.hidden = !lead;
  });
  $("costs-total").textContent = model ? money(model.costs) : "--";
  $("export-credit").textContent = model ? money(model.credit) : "--";
}

function showMonthPath(data, trustworthy) {
  const box = $("month-path");
  const today = data.today ? data.today.day : null;
  const now = new Date();
  const fraction = (now.getHours() * 60 + now.getMinutes()) / 1440;
  const model = trustworthy && data.days
    ? pathModel(data.days, data.projection, data.cycle.start, data.cycle.end, today, fraction)
    : null;
  if (!model) {
    box.innerHTML = "";
    box.removeAttribute("aria-label");
    return;
  }
  box.innerHTML = monthPathHtml(model, data.cycle.start, data.cycle.end);
  box.setAttribute("aria-label", amount(model.now.v) + " so far" +
    (model.ahead ? ", heading for " + amount(model.ahead.v) + " by " + shortDate(data.cycle.end) : ""));
}

/* --- live card --- */

async function refreshLive() {
  try {
    const data = await getJson("/api/live");
    currency = data.currency_symbol || "$";
    document.title = data.retailer + " Usage";
    $("page-title").textContent = data.retailer + " Usage";

    showLive(data.status);
    showPeakFlow(data.peak_flow);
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
    $("import-cost").textContent = cash(totals.import_cost);
    $("export-kwh").textContent = kwh(totals.export_kwh);
    $("fixed-total").textContent = money(totals.fixed_charge);
    $("cycle-days").textContent = totals.days + (totals.days === 1 ? " day" : " days");
    showLedger(totals, trustworthy);
    showMonthPath(data, trustworthy);

    if (data.today) {
      const net = $("today-net");
      net.textContent = trustworthy ? amount(data.today.net) : "--";
      net.className = "today-net " + (trustworthy ? (data.today.net < 0 ? "credit" : "payable") : "");
      $("today-detail").textContent = trustworthy
        ? data.today.import_kwh.toFixed(1) + " kWh in, " + data.today.export_kwh.toFixed(1) + " out"
        : "";
    }
    showExpected();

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
    showPeakFlow(null);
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

/* --- records: the best and worst whole days --- */

const RECORD_LABELS = {
  best_credit: "Best credit",
  highest_cost: "Highest cost",
  most_solar: "Most solar",
  least_solar: "Least solar",
  most_exported: "Most exported",
};
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function recordDate(iso, thisYear) {
  // "Tue 2 Dec", with the year only once it is not this one.
  const [year, month, day] = iso.split("-").map(Number);
  const weekday = WEEKDAYS[new Date(Date.UTC(year, month - 1, day)).getUTCDay()];
  return weekday + " " + shortDate(iso) + (year === thisYear ? "" : " " + year);
}

function recordsView(records, thisYear) {
  // The label already says credit or cost, so the amount is just the money.
  return (records || []).filter((r) => r && RECORD_LABELS[r.key]).map((r) => {
    const isMoney = r.key === "best_credit" || r.key === "highest_cost";
    const kinds = { best_credit: "credit", highest_cost: "payable",
                    most_solar: "solar", least_solar: "solar" };
    return {
      label: RECORD_LABELS[r.key],
      value: isMoney ? currency + Math.abs(r.value).toFixed(2) : r.value.toFixed(1) + " kWh",
      kind: kinds[r.key] || "",
      when: recordDate(r.day, thisYear),
      isNew: !!r.new,
    };
  });
}

async function refreshRecords() {
  let tiles = [];
  try {
    const data = await getJson("/api/records");
    currency = data.currency_symbol || currency;
    tiles = recordsView(data.records, new Date().getFullYear());
  } catch (err) {
    tiles = [];
  }
  // Hidden until there is a whole day to show, rather than an empty card.
  $("records-card").hidden = tiles.length === 0;
  $("records").innerHTML = tiles.map((tile) => `
    <div class="record ${tile.isNew ? "new" : ""}" role="listitem">
      ${tile.isNew ? '<span class="record-mark">New</span>' : ""}
      <div class="record-label">${tile.label}</div>
      <div class="record-value ${tile.kind}">${tile.value}</div>
      <div class="record-when">${tile.when}</div>
    </div>`).join("");
}

/* --- the next seven days --- */

function amount(net) {
  return currency + Math.abs(net).toFixed(2) + (net < 0 ? " credit" : "");
}

// What falls from the sky, from Open-Meteo's weather code (WMO). The code is the
// day's worst weather, so it is drawn beside the sun, never instead of it.
function precipitation(code) {
  if (code === 45 || code === 48) return "fog";
  if (code >= 51 && code <= 57) return "drizzle";
  if (code >= 61 && code <= 67) return "rain";
  if ((code >= 71 && code <= 77) || code === 85 || code === 86) return "snow";
  if (code >= 80 && code <= 82) return "showers";
  if (code >= 95) return "storm";
  return "";
}

function skyIcon(share, code) {
  // The sun glows brighter and throws longer rays the more of a cloudless
  // day's sunshine is forecast; clouds thicken as it falls.
  const fall = precipitation(code);
  const cloudy = share < 0.85 || fall !== "";
  const dull = share < 0.45;
  const cx = cloudy ? 25 : 32;
  const cy = cloudy ? 24 : 30;
  const parts = [];
  parts.push(`<circle class="sun-halo" cx="${cx}" cy="${cy}" r="${(14 + 16 * share).toFixed(1)}"
    fill="url(#sun-halo)" opacity="${(0.25 + 0.75 * share).toFixed(2)}"/>`);
  if (!dull) {
    const reach = 15 + 3 + 7 * share;
    for (let ray = 0; ray < 8; ray++) {
      const angle = (Math.PI / 4) * ray;
      const x1 = cx + 15 * Math.cos(angle), y1 = cy + 15 * Math.sin(angle);
      const x2 = cx + reach * Math.cos(angle), y2 = cy + reach * Math.sin(angle);
      parts.push(`<line class="sun-ray" x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}"
        x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" opacity="${share.toFixed(2)}"/>`);
    }
  }
  parts.push(`<circle class="sun-core" cx="${cx}" cy="${cy}" r="11" fill="url(#sun-core)"
    opacity="${dull ? 0.35 : 1}"/>`);
  if (cloudy) {
    const scale = Math.min(Math.max(1.25 - share, 0.72), 1.1).toFixed(2);
    parts.push(`<g class="cloud" fill="url(${dull ? "#cloud-dark" : "#cloud-light"})"
      transform="translate(34 46) scale(${scale}) translate(-34 -46)">
      <circle cx="24" cy="44" r="8"/><circle cx="34" cy="38" r="11"/><circle cx="44" cy="44" r="8"/>
      <rect x="24" y="44" width="20" height="8"/></g>`);
  }
  if (fall === "drizzle") {
    parts.push(`<g class="drops">${[26, 34, 42].map((x) =>
      `<line x1="${x}" y1="56" x2="${x - 1}" y2="59"/>`).join("")}</g>`);
  } else if (fall === "rain" || fall === "showers") {
    const xs = fall === "rain" ? [25, 33, 41] : [30, 40];
    parts.push(`<g class="drops">${xs.map((x) =>
      `<line x1="${x}" y1="55" x2="${x - 3}" y2="62"/>`).join("")}</g>`);
  } else if (fall === "snow") {
    parts.push(`<g class="flakes">${[26, 34, 42].map((x, i) =>
      `<circle cx="${x}" cy="${57 + (i % 2) * 3}" r="1.8"/>`).join("")}</g>`);
  } else if (fall === "storm") {
    parts.push(`<polygon class="bolt" points="36,52 30,60 34,60 31,66 40,57 35,57 38,52"/>`);
  } else if (fall === "fog") {
    parts.push(`<g class="fog">${[54, 59].map((y) =>
      `<line x1="16" y1="${y}" x2="52" y2="${y}"/>`).join("")}</g>`);
  }
  return `<svg viewBox="0 0 64 66" aria-hidden="true">${parts.join("")}</svg>`;
}

function gaugeScale(days) {
  // One scale for the week, cost at one end and credit at the other, so the
  // days can be compared at a glance. Zero is always on it.
  const top = Math.max(0, ...days.map((d) => d.high));
  const bottom = Math.min(0, ...days.map((d) => d.low));
  const span = top - bottom || 1;
  return (value) => +((100 * (top - value)) / span).toFixed(1);
}

function gauge(at, d) {
  // Where the day's range, estimate and zero sit on the week's scale - and where
  // zero falls inside the range, so the part that costs is red and the rest green.
  const hi = at(d.high), lo = at(d.low), zero = at(0);
  const zeroIn = lo > hi ? Math.min(Math.max((100 * (zero - hi)) / (lo - hi), 0), 100)
                         : (d.net < 0 ? 0 : 100);
  return { hi, lo, dot: at(d.net), zero, zeroIn: +zeroIn.toFixed(1) };
}

function daylightText(seconds) {
  // Sunrise to sunset, to the minute: "15h 4m".
  if (seconds === null || seconds === undefined) return "";
  const minutes = Math.round(seconds / 60);
  return Math.floor(minutes / 60) + "h " + (minutes % 60) + "m";
}

// A sun half above the horizon, for the daylight line.
const DAYLIGHT_ICON = '<svg viewBox="0 0 16 12" aria-hidden="true"><path d="M3 10a5 5 0 0 1 10 0z"/>' +
  '<line x1="0" y1="10.5" x2="16" y2="10.5"/><line x1="8" y1="0.5" x2="8" y2="2.5"/>' +
  '<line x1="2.3" y1="3.3" x2="3.7" y2="4.7"/><line x1="13.7" y1="3.3" x2="12.3" y2="4.7"/></svg>';

function outlookView(data) {
  // What the card says and draws, worked out apart from the page so it can be tested.
  const none = (note) => ({ total: "", kind: "", tiles: [], note });
  if (!data) return none("Outlook unavailable.");
  if (data.state === "no_location") return none("Set your location in Settings.");
  if (data.state === "learning") {
    return none("Needs " + data.needed + " days with weather. " + data.days + " so far.");
  }
  if (data.state !== "ok") {
    return none(data.weather && data.weather.last_error ? "Weather unavailable."
                                                        : "Fetching weather.");
  }
  const at = gaugeScale(data.days);
  const tiles = data.days.map((d) => ({
    name: d.weekday + " " + Number(d.day.slice(8)),
    sky: d.sky,
    temp: Math.round(d.temp_c) + "\u00b0",
    amount: (d.rough ? "~" : "") + amount(d.net),
    kind: d.net < 0 ? "credit" : "payable",
    rough: !!d.rough,
    share: d.sun_share,
    code: d.code,
    range: "Likely " + amount(d.high) + " to " + amount(d.low),
    gauge: gauge(at, d),
    daylight: daylightText(d.daylight_s),
    marker: d.marker || "",
  }));
  const notes = ["Usually within " + currency + data.typical_miss.toFixed(2) + " a day."];
  if (data.days.some((d) => d.rough)) notes.push("~ Weather unlike any day recorded yet.");
  return { total: amount(data.net), kind: data.net < 0 ? "credit" : "payable", tiles,
           note: notes.join(" ") };
}

let outlookShown = false;

function showOutlook(data) {
  const view = outlookView(data);
  const total = $("outlook-total");
  total.textContent = view.total;
  total.className = "week-total " + view.kind;
  $("outlook-note").textContent = view.note;
  const strip = $("forecast");
  strip.innerHTML = view.tiles.map((tile, index) => `
    <div class="day ${tile.rough ? "rough" : ""} ${tile.marker ? "marked" : ""}" role="listitem" style="--sun:${tile.share};--i:${index}"
         title="${tile.range}"
         aria-label="${[tile.marker, tile.name, tile.sky, tile.temp,
                        tile.daylight && tile.daylight + " of daylight", tile.amount].filter(Boolean).join(", ")}">
      ${tile.marker ? `<span class="day-mark">${tile.marker}</span>` : ""}
      <div class="day-sky">${skyIcon(tile.share, tile.code)}</div>
      <div class="day-when"><span class="day-name">${tile.name}</span>
        <span class="day-weather">${tile.sky} ${tile.temp}</span>
        ${tile.daylight ? `<span class="day-light" title="Sunrise to sunset">${DAYLIGHT_ICON}${tile.daylight}</span>` : ""}</div>
      <div class="gauge" style="--hi:${tile.gauge.hi}%;--lo:${tile.gauge.lo}%;--dot:${tile.gauge.dot}%;--zero:${tile.gauge.zero}%;--zero-in:${tile.gauge.zeroIn}%">
        <span class="gauge-zero"></span><span class="gauge-range"></span>
        <span class="gauge-dot ${tile.kind}"></span></div>
      <div class="day-amount ${tile.kind}">${tile.amount}</div>
    </div>`).join("");
  // The one moment of motion: the week's gauges grow in, first time only.
  if (!outlookShown && view.tiles.length) {
    strip.classList.add("reveal");
    outlookShown = true;
  } else {
    strip.classList.remove("reveal");
  }
}

function expectedText(data, today) {
  // The whole-day estimate for today, under what today has come to so far.
  // Only for the day it was made for: past midnight it belongs to yesterday.
  const guess = data && data.state === "ok" ? data.today : null;
  if (!guess || guess.day !== today) return "";
  return "Expected " + amount(guess.net);
}

async function refreshOutlook() {
  let data = null;
  try {
    data = await getJson("/api/outlook");
    currency = data.currency_symbol || currency;
  } catch (err) {
    data = null;
  }
  showOutlook(data);
  lastOutlook = data;
  showExpected();
}

let lastOutlook = null;

function showExpected() {
  const now = new Date();
  const today = now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0") + "-" +
    String(now.getDate()).padStart(2, "0");
  $("today-expected").textContent = expectedText(lastOutlook, today);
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

/* --- Live: gauges for what is flowing right now --- */

const GAUGES = [
  { key: "solar", label: "Solar", colour: "#fbbf24" },
  { key: "toBattery", label: "To battery", colour: "#38bdf8" },
  { key: "toGrid", label: "To grid", colour: "#10b981" },
  { key: "fromGrid", label: "From grid", colour: "#f43f5e" },
  { key: "home", label: "Home", colour: "#a78bfa" },
];
const SWEEP = 120;          // degrees either side of straight up

function dialScale(ratedKw) {
  // Full scale: the inverter's rating rounded up to a whole tick, so every
  // gauge shares one scale and can be compared at a glance.
  const rated = ratedKw > 0 ? ratedKw : 10;
  const step = rated <= 6 ? 1 : rated <= 14 ? 2 : 5;
  return { max: Math.ceil(rated / step - 1e-9) * step, step };
}

function flows(reading) {
  // The four things the gauges show, from the inverter's signed readings:
  // grid positive when drawing, battery positive when charging.
  const part = (value, sign) => (value === null || value === undefined ? null
    : Math.max(0, sign * value));
  // What the house uses is whatever is left over: everything coming in (solar,
  // the grid, the battery) less everything going out. Only when all three are known.
  const known = [reading.solar_kw, reading.grid_kw, reading.battery_kw]
    .every((value) => value !== null && value !== undefined);
  return {
    home: known ? Math.max(0, reading.solar_kw + reading.grid_kw - reading.battery_kw) : null,
    solar: part(reading.solar_kw, 1),
    toBattery: part(reading.battery_kw, 1),
    fromBattery: part(reading.battery_kw, -1),
    toGrid: part(reading.grid_kw, -1),
    fromGrid: part(reading.grid_kw, 1),
  };
}

function needleAngle(value, max) {
  // -120 degrees at zero, +120 at full scale; pinned at the ends.
  if (value === null || value === undefined) return -SWEEP;
  return -SWEEP + (2 * SWEEP * Math.min(Math.max(value / max, 0), 1));
}

function kwText(value) {
  return value === null || value === undefined ? "--" : value.toFixed(2) + " kW";
}

function socView(pct, batteryKw) {
  if (pct === null || pct === undefined) return { text: "--", width: 0, level: "", state: "" };
  const width = Math.min(Math.max(pct, 0), 100);
  let state = "Idle";
  if (batteryKw > 0.05) state = "Charging";
  if (batteryKw < -0.05) state = "Discharging";
  return { text: Math.round(width) + "%", width,
           level: width < 20 ? "low" : width < 50 ? "mid" : "high", state };
}

function arcPoint(angle, radius) {
  const rad = (angle * Math.PI) / 180;
  return [100 + radius * Math.sin(rad), 100 - radius * Math.cos(rad)];
}

function gaugeHtml(gauge, scale) {
  // A dial drawn once; each reading only turns the needle and fills the arc.
  const [x0, y0] = arcPoint(-SWEEP, 80);
  const [x1, y1] = arcPoint(SWEEP, 80);
  const arc = `M${x0.toFixed(1)},${y0.toFixed(1)} A80,80 0 1 1 ${x1.toFixed(1)},${y1.toFixed(1)}`;
  const ticks = [];
  for (let kw = 0; kw <= scale.max; kw += scale.step) {
    const angle = needleAngle(kw, scale.max);
    const [ax, ay] = arcPoint(angle, 70);
    const [bx, by] = arcPoint(angle, 62);
    const [tx, ty] = arcPoint(angle, 50);
    ticks.push(`<line class="g-tick" x1="${ax.toFixed(1)}" y1="${ay.toFixed(1)}" x2="${bx.toFixed(1)}" y2="${by.toFixed(1)}"/>`);
    ticks.push(`<text class="g-num" x="${tx.toFixed(1)}" y="${(ty + 4).toFixed(1)}">${kw}</text>`);
  }
  return `<figure class="gauge-dial" id="dial-${gauge.key}" style="--accent:${gauge.colour}">
    <svg viewBox="0 0 200 150" aria-hidden="true">
      <path class="g-track" d="${arc}"/>
      <path class="g-fill" d="${arc}" pathLength="100" stroke-dasharray="0 100"/>
      ${ticks.join("")}
      <g class="g-needle" style="transform: rotate(${-SWEEP}deg)">
        <line x1="100" y1="104" x2="100" y2="34"/>
      </g>
      <circle class="g-hub" cx="100" cy="100" r="7"/>
    </svg>
    <figcaption><span class="g-value">--</span><span class="g-label">${gauge.label}</span>
      <span class="g-note"></span></figcaption>
  </figure>`;
}

let liveTimer = null;
let liveScaleMax = null;
let liveOpener = null;

function showLiveReading(data) {
  const reading = (data && data.reading) || {};
  const scale = dialScale(reading.rated_kw);
  if (scale.max !== liveScaleMax) {
    $("gauges").innerHTML = GAUGES.map((g) => gaugeHtml(g, scale)).join("");
    liveScaleMax = scale.max;
  }
  const now = flows(reading);
  GAUGES.forEach((g) => {
    const dial = $("dial-" + g.key);
    const value = now[g.key];
    dial.querySelector(".g-needle").style.transform = `rotate(${needleAngle(value, scale.max)}deg)`;
    const share = value === null ? 0 : Math.min(value / scale.max, 1) * 100;
    dial.querySelector(".g-fill").setAttribute("stroke-dasharray", share.toFixed(1) + " 100");
    dial.querySelector(".g-value").textContent = kwText(value);
    dial.classList.toggle("unset", value === null);
    dial.setAttribute("aria-label", g.label + " " + kwText(value));
  });
  // The battery dial shows charging; when it is supplying instead, say so under it.
  $("dial-toBattery").querySelector(".g-note").textContent =
    now.fromBattery > 0.05 ? "Supplying " + kwText(now.fromBattery) : "";

  const soc = socView(reading.soc_pct, reading.battery_kw);
  $("soc-value").textContent = soc.text;
  $("soc-fill").style.width = soc.width + "%";
  $("soc-fill").className = "soc-fill " + soc.level;
  $("soc-state").textContent = soc.state;

  const missing = [["solar_kw", "Solar power"], ["battery_kw", "Battery power"],
                   ["soc_pct", "Battery charge"], ["grid_kw", "Grid power"]]
    .filter(([key]) => data && data.reading && data.reading[key] === null).map(([, name]) => name);
  let note = "";
  if (!data || !data.ok) note = "Cannot read the inverter.";
  else if (missing.length) note = "Not set in Settings: " + missing.join(", ") + ".";
  $("live-note").textContent = note;
  $("live-panel").classList.toggle("stale", !data || !data.ok);
}

async function refreshPower() {
  try {
    showLiveReading(await getJson("/api/power"));
  } catch (err) {
    showLiveReading(null);
  }
}

function openLive() {
  liveOpener = document.activeElement;
  $("live-panel").classList.add("open");
  $("live-backdrop").classList.add("open");
  $("live-open").setAttribute("aria-expanded", "true");
  $("live-close").focus();
  refreshPower();
  liveTimer = setInterval(refreshPower, 5000);
}

function closeLive() {
  $("live-panel").classList.remove("open");
  $("live-backdrop").classList.remove("open");
  $("live-open").setAttribute("aria-expanded", "false");
  clearInterval(liveTimer);
  liveTimer = null;
  if (liveOpener && liveOpener.focus) liveOpener.focus();
}

function wireLive() {
  $("live-open").addEventListener("click", () => (liveTimer ? closeLive() : openLive()));
  $("live-close").addEventListener("click", closeLive);
  $("live-backdrop").addEventListener("click", closeLive);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && liveTimer) closeLive();
  });
}

async function start() {
  wireLive();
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
  await refreshOutlook();
  await refreshRecords();
  setInterval(refreshLive, pollSeconds * 1000);
  // The forecast is fetched every few hours; checking every ten minutes is plenty.
  setInterval(refreshOutlook, 10 * 60 * 1000);
  // The daily chart and the history change far more slowly than the live figure.
  setInterval(async () => {
    await refreshHistory();
    await refreshDaily();
    await refreshRecords();
  }, Math.max(pollSeconds * 12, 60) * 1000);
}

start();
