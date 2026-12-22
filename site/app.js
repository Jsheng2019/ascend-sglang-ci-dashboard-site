"use strict";

const NIGHTLY_FILE = "nightly-test-npu.yml";
const NIGHTLY_PR_FILE = "nightly-pr-test-npu.yml";
const DAY_MS = 24 * 60 * 60 * 1000;
const STAT_IDS = [
  "stat-jobs-passed",
  "stat-failed",
  "stat-skip-cncl",
  "stat-tests-passed",
  "stat-pass-rate",
  "stat-duration",
];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const ZONE_LABELS = {
  local: "Local time",
  "Asia/Shanghai": "Beijing time",
  "America/Los_Angeles": "Pacific time",
  UTC: "UTC",
};
const RESULTS_ORDER = { failure: 0, cancelled: 1, success: 2, skipped: 3 };
const SEVERITY = { failure: 5, cancelled: 4, running: 3, success: 2, skipped: 1, unknown: 0 };
const MATRIX_ICONS = {
  success: { icon: "bi-check-lg", className: "text-success", label: "Pass" },
  failure: { icon: "bi-x-lg", className: "text-danger", label: "Fail" },
  cancelled: { icon: "bi-ban", className: "text-warning", label: "Cancelled" },
  running: { icon: "bi-hourglass-split", className: "text-primary", label: "Running" },
  skipped: { icon: "bi-circle", className: "text-secondary", label: "Skipped" },
  unknown: { icon: "bi-question-circle-fill", className: "text-secondary", label: "Unknown" },
};
const STATUS_BADGES = {
  success: { label: "Pass", className: "badge-pass" },
  failure: { label: "Fail", className: "badge-fail" },
  cancelled: { label: "Cancelled", className: "badge-cancelled" },
  skipped: { label: "Skipped", className: "badge-skipped" },
  running: { label: "Running", className: "badge-running" },
  unknown: { label: "Unknown", className: "badge-skipped" },
};

const state = {
  data: null,
  windowDays: 30,
  timeZone: "Asia/Shanghai",
  selected: null,
  trendMode: "rate",
  matrixWorkflow: "all",
  showPassingJobs: true,
  chart: null,
};

const formatterCache = new Map();

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function zoneOf(option) {
  return option === "local" ? undefined : option;
}

function formatterFor(zoneOption, options) {
  const key = `${zoneOption}|${JSON.stringify(options)}`;
  if (!formatterCache.has(key)) {
    formatterCache.set(key, new Intl.DateTimeFormat("en-US", { ...options, timeZone: zoneOf(zoneOption) }));
  }
  return formatterCache.get(key);
}

function dateKeyInZone(date, zoneOption) {
  const parts = formatterFor(zoneOption, { year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(date);
  const value = (type) => parts.find((part) => part.type === type).value;
  return `${value("year")}-${value("month")}-${value("day")}`;
}

function formatDateTime(date, zoneOption) {
  const parts = formatterFor(zoneOption, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const value = (type) => parts.find((part) => part.type === type).value;
  return `${value("year")}/${value("month")}/${value("day")} ${value("hour")}:${value("minute")}:${value("second")}`;
}

function dateParts(dateKey) {
  const [year, month, day] = dateKey.split("-").map(Number);
  const weekday = WEEKDAYS[new Date(Date.UTC(year, month - 1, day)).getUTCDay()];
  return { main: `${MONTHS[month - 1]} ${day}`, weekday };
}

function formatDuration(seconds) {
  if (typeof seconds !== "number" || Number.isNaN(seconds)) return "—";
  const total = Math.max(0, Math.floor(seconds));
  if (total >= 3600) return `${Math.floor(total / 3600)}h ${Math.floor((total % 3600) / 60)}m`;
  if (total >= 60) return `${Math.floor(total / 60)}m`;
  return `${total}s`;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function parseDate(value) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function runStart(run) {
  return parseDate(run.run_started_at) || parseDate(run.created_at) || new Date(0);
}

function windowStart() {
  const generated = parseDate(state.data.generated_at) || new Date();
  return new Date(generated.getTime() - state.windowDays * DAY_MS);
}

function filteredRows() {
  const since = windowStart();
  const rows = [];
  for (const workflow of state.data.workflows) {
    for (const run of workflow.runs || []) {
      const start = runStart(run);
      if (start < since) continue;
      rows.push({ workflow, run, start, dateKey: dateKeyInZone(start, state.timeZone) });
    }
  }
  return rows;
}

function isNightlyPr(workflow) {
  return workflow.file === NIGHTLY_PR_FILE || /pr/i.test(workflow.file || "");
}

function workflowOrder(workflow) {
  if (workflow.file === NIGHTLY_FILE) return 0;
  if (workflow.file === NIGHTLY_PR_FILE) return 1;
  return 2;
}

function sortOverviewRows(rows) {
  return rows.slice().sort((a, b) => {
    if (a.dateKey !== b.dateKey) return a.dateKey < b.dateKey ? 1 : -1;
    const order = workflowOrder(a.workflow) - workflowOrder(b.workflow);
    if (order !== 0) return order;
    if (a.start.getTime() !== b.start.getTime()) return b.start.getTime() - a.start.getTime();
    return (b.run.id || 0) - (a.run.id || 0);
  });
}

function hasJobDetails(run) {
  return Array.isArray(run.jobs) && run.jobs.length > 0;
}

function findSelectedRow(rows) {
  if (!state.selected) return null;
  return (
    rows.find(
      (row) => row.workflow.file === state.selected.workflowFile && row.run.id === state.selected.runId
    ) || null
  );
}

function ensureSelection(rows) {
  const current = findSelectedRow(rows);
  if (current) return current;
  const fallback = sortOverviewRows(rows).find((row) => hasJobDetails(row.run)) || null;
  state.selected = fallback ? { workflowFile: fallback.workflow.file, runId: fallback.run.id } : null;
  return fallback;
}

function passStats(summary) {
  const success = summary?.success || 0;
  const failure = summary?.failure || 0;
  return { success, failure, denom: success + failure };
}

function rateClass(percent) {
  if (percent > 90) return "rate-high";
  if (percent >= 70) return "rate-mid";
  return "rate-low";
}

function rateColor(percent) {
  if (percent > 90) return cssVar("--color-success") || "#198754";
  if (percent >= 70) return cssVar("--color-rate-mid") || "#cc9a06";
  return cssVar("--color-danger") || "#dc3545";
}

function passRateText(summary) {
  const { success, denom } = passStats(summary);
  if (denom === 0) return { text: "—", className: "text-muted" };
  const percent = Math.round((success / denom) * 100);
  return { text: `${percent}%`, className: rateClass(percent) };
}

function median(values) {
  const sorted = values.slice().sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function slowThresholds(rows) {
  const durationsByWorkflow = new Map();
  for (const row of rows) {
    if (row.run.status !== "completed" || row.run.duration_seconds == null) continue;
    const list = durationsByWorkflow.get(row.workflow.file) || [];
    list.push(row.run.duration_seconds);
    durationsByWorkflow.set(row.workflow.file, list);
  }
  const thresholds = new Map();
  for (const [file, durations] of durationsByWorkflow) {
    if (durations.length >= 3) thresholds.set(file, median(durations) * 1.5);
  }
  return thresholds;
}

function jobCategory(job) {
  const conclusion = job.conclusion;
  if (conclusion === "success" || conclusion === "failure" || conclusion === "cancelled" || conclusion === "skipped") {
    return conclusion;
  }
  if (conclusion === null || conclusion === undefined || conclusion === "") {
    return job.status === "completed" ? "unknown" : "running";
  }
  if (conclusion === "timed_out" || conclusion === "startup_failure") return "failure";
  if (conclusion === "neutral" || conclusion === "stale") return "skipped";
  return "unknown";
}

function jobStatusBadge(job) {
  const category = jobCategory(job);
  if (category === "running") {
    const status = String(job.status || "").toLowerCase();
    if (["queued", "waiting", "pending", "requested"].includes(status)) {
      return { label: "Queued", className: "badge-running" };
    }
    if (status === "scheduled") return { label: "Scheduled", className: "badge-scheduled" };
    return { label: "Running", className: "badge-running" };
  }
  return STATUS_BADGES[category];
}

function runIcon(run) {
  if (run.status !== "completed") return '<i class="bi bi-hourglass-split text-warning"></i>';
  switch (run.conclusion) {
    case "success":
      return '<i class="bi bi-check-circle-fill text-success"></i>';
    case "failure":
      return '<i class="bi bi-x-circle-fill text-danger"></i>';
    case "cancelled":
      return '<i class="bi bi-ban text-warning"></i>';
    case "skipped":
      return '<i class="bi bi-skip-forward-fill text-secondary"></i>';
    default:
      return '<i class="bi bi-question-circle-fill text-secondary"></i>';
  }
}

function durationHtml(run, threshold) {
  const text = formatDuration(run.duration_seconds);
  if (run.status !== "completed") {
    return `<span class="text-primary text-nowrap"><i class="bi bi-hourglass-split me-1"></i>${text}</span>`;
  }
  if (threshold != null && run.duration_seconds != null && run.duration_seconds >= threshold) {
    return `<span class="slow-duration">${text}</span>`;
  }
  return text;
}

function renderUpdatedAt() {
  const element = document.getElementById("updated-at");
  const generated = parseDate(state.data.generated_at);
  if (!generated) {
    element.textContent = "Updated time unavailable";
    return;
  }
  const label = ZONE_LABELS[state.timeZone] || state.timeZone;
  element.textContent = `${formatDateTime(generated, state.timeZone)} (${label})`;
}

function renderOverviewBadge(row) {
  const element = document.getElementById("overview-badge");
  if (!row) {
    element.textContent = "No run selected";
    return;
  }
  const date = dateParts(row.dateKey).main;
  element.textContent = `${date} · ${row.workflow.name} · #${row.run.run_number}`;
}

function setStat(id, text, className) {
  const element = document.getElementById(id);
  element.textContent = text;
  element.className = "fs-4" + (className ? ` ${className}` : "");
}

function renderStats(row) {
  const run = row?.run;
  if (!run) {
    for (const id of STAT_IDS) setStat(id, "—", "text-muted");
    return;
  }
  if (!Array.isArray(run.jobs)) {
    for (const id of STAT_IDS) setStat(id, "Job details unavailable", "stat-unavailable text-muted");
    return;
  }
  const summary = run.summary || {};
  const { success, failure, denom } = passStats(summary);
  const skipped = (summary.cancelled || 0) + (summary.skipped || 0);
  const rate = passRateText(summary);
  setStat("stat-jobs-passed", `${success}/${denom}`, "");
  setStat("stat-failed", String(failure), "text-danger");
  setStat("stat-skip-cncl", skipped > 0 ? String(skipped) : "—", skipped > 0 ? "text-danger" : "text-muted");
  setStat("stat-tests-passed", "—", "");
  setStat("stat-pass-rate", rate.text, rate.className);
  setStat("stat-duration", formatDuration(run.duration_seconds), "");
}

function overviewRowHtml(row, date, rowspan, thresholds) {
  const { workflow, run } = row;
  const summary = run.summary || {};
  const { success, failure, denom } = passStats(summary);
  const skipped = (summary.cancelled || 0) + (summary.skipped || 0);
  const rate = passRateText(summary);
  const selected =
    state.selected && state.selected.workflowFile === workflow.file && state.selected.runId === run.id;
  const cells = [];
  if (rowspan > 0) {
    cells.push(
      `<td rowspan="${rowspan}" class="overview-date"><div>${date.main}</div><div class="text-muted">${date.weekday}</div></td>`
    );
  }
  cells.push(`<td>${escapeHtml(workflow.name)}</td>`);
  if (!Array.isArray(run.jobs)) {
    cells.push('<td colspan="3" class="text-center text-muted small">Job details unavailable</td>');
  } else {
    cells.push(`<td class="text-center">${success}/${denom}</td>`);
    cells.push(`<td class="text-center">${failure > 0 ? `<span class="text-danger fw-bold">${failure}</span>` : "0"}</td>`);
    cells.push(`<td class="text-center">${skipped > 0 ? skipped : "—"}</td>`);
  }
  cells.push('<td class="text-center">—</td>');
  cells.push(`<td class="text-center ${rate.className} fw-semibold">${rate.text}</td>`);
  cells.push(`<td class="text-center">${durationHtml(run, thresholds.get(workflow.file))}</td>`);
  cells.push(
    `<td class="text-center text-nowrap">${runIcon(run)} <a href="${escapeHtml(run.html_url)}" target="_blank" rel="noopener noreferrer">#${escapeHtml(run.run_number)}</a></td>`
  );
  const rowClass = selected ? ' class="row-selected"' : "";
  return `<tr${rowClass} data-workflow="${escapeHtml(workflow.file)}" data-run-id="${escapeHtml(run.id)}">${cells.join("")}</tr>`;
}

function renderOverview(rows) {
  const sorted = sortOverviewRows(rows);
  const thresholds = slowThresholds(rows);
  const body = document.getElementById("overview-body");
  const html = [];
  let index = 0;
  while (index < sorted.length) {
    let end = index;
    while (end < sorted.length && sorted[end].dateKey === sorted[index].dateKey) end += 1;
    const group = sorted.slice(index, end);
    const date = dateParts(group[0].dateKey);
    group.forEach((row, offset) => {
      html.push(overviewRowHtml(row, date, offset === 0 ? group.length : 0, thresholds));
    });
    index = end;
  }
  body.innerHTML =
    html.join("") ||
    '<tr><td colspan="9" class="text-center text-muted py-3">No runs in this window.</td></tr>';
}

function compareJobs(a, b) {
  const rank = (job) => RESULTS_ORDER[jobCategory(job)] ?? 4;
  const diff = rank(a) - rank(b);
  if (diff !== 0) return diff;
  return String(a.name || "").localeCompare(String(b.name || ""));
}

function jobRowHtml(job) {
  const category = jobCategory(job);
  const badge = jobStatusBadge(job);
  const labels = (job.runner_labels || []).join(", ") || job.runner_name || "";
  const title = labels || "No runner labels";
  const duration =
    job.status !== "completed"
      ? `<span class="text-primary text-nowrap"><i class="bi bi-hourglass-split me-1"></i>${formatDuration(job.duration_seconds)}</span>`
      : formatDuration(job.duration_seconds);
  const log = job.html_url
    ? `<a href="${escapeHtml(job.html_url)}" target="_blank" rel="noopener noreferrer" class="log-link" title="Open job log on GitHub" aria-label="Open job log on GitHub"><i class="bi bi-box-arrow-up-right"></i></a>`
    : "—";
  const rowClass = category === "failure" ? ' class="row-failed"' : "";
  return `<tr${rowClass}>
    <td class="job-name" title="${escapeHtml(title)}">${escapeHtml(job.name || "")}</td>
    <td><span class="badge status-badge ${badge.className}">${badge.label}</span></td>
    <td class="text-nowrap">${duration}</td>
    <td>${log}</td>
  </tr>`;
}

function renderTestResults(row) {
  const badge = document.getElementById("results-badge");
  const empty = document.getElementById("results-empty");
  const wrapper = document.getElementById("results-wrapper");
  const body = document.getElementById("results-body");
  if (!row) {
    badge.textContent = "Select a run";
    empty.textContent = "Select a run in the Daily Run Overview to see its jobs.";
    empty.classList.remove("d-none");
    wrapper.classList.add("d-none");
    body.innerHTML = "";
    return;
  }
  const run = row.run;
  empty.classList.add("d-none");
  wrapper.classList.remove("d-none");
  if (!Array.isArray(run.jobs)) {
    badge.textContent = "Job details unavailable";
    body.innerHTML =
      '<tr><td colspan="4" class="text-center text-muted py-3">Job details unavailable</td></tr>';
    return;
  }
  const jobs = run.jobs.slice().sort(compareJobs);
  const passed = jobs.filter((job) => jobCategory(job) === "success").length;
  badge.textContent = `${passed}/${jobs.length} passed`;
  body.innerHTML =
    jobs.map(jobRowHtml).join("") ||
    '<tr><td colspan="4" class="text-center text-muted py-3">No jobs in this run.</td></tr>';
}

function trendDates(rows) {
  return Array.from(new Set(rows.map((row) => row.dateKey))).sort();
}

function trendValue(workflow, dateKey, rows) {
  const dayRows = rows.filter(
    (row) => row.workflow === workflow && row.dateKey === dateKey && row.run.status === "completed"
  );
  if (dayRows.length === 0) return null;
  if (state.trendMode === "rate") {
    let success = 0;
    let denom = 0;
    for (const row of dayRows) {
      const stats = passStats(row.run.summary);
      success += stats.success;
      denom += stats.denom;
    }
    return denom === 0 ? null : Math.round((success / denom) * 1000) / 10;
  }
  let seconds = 0;
  let found = false;
  for (const row of dayRows) {
    if (row.run.duration_seconds != null) {
      seconds += row.run.duration_seconds;
      found = true;
    }
  }
  return found ? Math.round((seconds / 3600) * 100) / 100 : null;
}

function seriesColor(index) {
  const names = ["--chart-series-1", "--chart-series-2"];
  return cssVar(names[index % names.length]) || "#0d6efd";
}

function renderTrend(rows) {
  document.getElementById("trend-window").innerHTML = `<i class="bi bi-calendar3"></i> Last ${state.windowDays} days`;
  if (typeof Chart === "undefined") return;
  const dates = trendDates(rows);
  const labels = dates.map((key) => dateParts(key).main);
  const isRate = state.trendMode === "rate";
  const datasets = state.data.workflows.map((workflow, index) => {
    const color = seriesColor(index);
    const dataset = {
      label: workflow.name,
      data: dates.map((key) => trendValue(workflow, key, rows)),
      borderColor: color,
      backgroundColor: color,
      tension: 0.2,
      spanGaps: false,
      borderWidth: 2,
      pointRadius: 3,
      pointHoverRadius: 5,
      pointBackgroundColor: color,
      pointBorderColor: color,
    };
    if (isRate) {
      dataset.pointBackgroundColor = (ctx) =>
        ctx.raw == null ? "transparent" : rateColor(ctx.raw);
      dataset.pointBorderColor = dataset.pointBackgroundColor;
    }
    return dataset;
  });
  const config = {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: {
          position: "top",
          labels: {
            boxWidth: 8,
            usePointStyle: true,
            generateLabels: (chart) =>
              Chart.defaults.plugins.legend.labels
                .generateLabels(chart)
                .map((item) => ({ ...item, fillStyle: seriesColor(item.datasetIndex) })),
          },
        },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const value = ctx.parsed.y;
              if (value == null) return `${ctx.dataset.label}: —`;
              return isRate
                ? `${ctx.dataset.label}: ${value.toFixed(1)}%`
                : `${ctx.dataset.label}: ${value.toFixed(2)} h`;
            },
          },
        },
      },
      scales: {
        x: { ticks: { maxRotation: 0, autoSkip: true } },
        y: isRate
          ? {
              min: 0,
              max: 105,
              title: { display: true, text: "Test Pass Rate %" },
              ticks: { stepSize: 20, includeBounds: false, callback: (value) => `${value}%` },
            }
          : {
              beginAtZero: true,
              title: { display: true, text: "Total Duration (hours)" },
            },
      },
    },
  };
  if (state.chart) state.chart.destroy();
  state.chart = new Chart(document.getElementById("trend-chart"), config);
}

function matrixWorkflows() {
  const workflows = state.data.workflows;
  if (state.matrixWorkflow === "nightly") return workflows.filter((workflow) => !isNightlyPr(workflow));
  if (state.matrixWorkflow === "nightly-pr") return workflows.filter((workflow) => isNightlyPr(workflow));
  return workflows.slice();
}

function buildMatrix(rows, workflows) {
  const dateSet = new Set();
  const sections = [];
  for (const workflow of workflows) {
    const workflowRows = rows.filter((row) => row.workflow === workflow);
    for (const row of workflowRows) dateSet.add(row.dateKey);
    const cells = new Map();
    const jobNames = new Set();
    for (const row of workflowRows) {
      if (!Array.isArray(row.run.jobs)) continue;
      for (const job of row.run.jobs) {
        const name = job.name || "(unnamed job)";
        jobNames.add(name);
        const category = jobCategory(job);
        let byJob = cells.get(row.dateKey);
        if (!byJob) {
          byJob = new Map();
          cells.set(row.dateKey, byJob);
        }
        const existing = byJob.get(name);
        if (!existing || SEVERITY[category] > SEVERITY[existing.category]) {
          byJob.set(name, { category, job });
        }
      }
    }
    sections.push({ workflow, cells, jobNames });
  }
  return { dates: Array.from(dateSet).sort().reverse(), sections };
}

function visibleJobNames(section) {
  const names = Array.from(section.jobNames).sort((a, b) => a.localeCompare(b));
  if (state.showPassingJobs) return names;
  return names.filter((name) => {
    for (const byJob of section.cells.values()) {
      const entry = byJob.get(name);
      if (entry && entry.category !== "success") return true;
    }
    return false;
  });
}

function matrixCellHtml(section, dateKey, jobName) {
  const entry = section.cells.get(dateKey)?.get(jobName);
  if (!entry) return '<td class="matrix-cell text-muted">—</td>';
  const info = MATRIX_ICONS[entry.category] || MATRIX_ICONS.unknown;
  const title = `${info.label} — ${dateParts(dateKey).main}`;
  if (entry.category === "failure" && entry.job.html_url) {
    return `<td class="matrix-cell"><a href="${escapeHtml(entry.job.html_url)}" target="_blank" rel="noopener noreferrer" class="${info.className}" title="${escapeHtml(title)} (open job on GitHub)"><i class="bi ${info.icon}"></i></a></td>`;
  }
  return `<td class="matrix-cell"><i class="bi ${info.icon} ${info.className}" title="${escapeHtml(title)}"></i></td>`;
}

function totalRowHtml(sections, dates) {
  const cells = dates
    .map((dateKey) => {
      let success = 0;
      let denom = 0;
      for (const section of sections) {
        const byJob = section.cells.get(dateKey);
        if (!byJob) continue;
        for (const entry of byJob.values()) {
          if (entry.category === "success") {
            success += 1;
            denom += 1;
          } else if (entry.category === "failure") {
            denom += 1;
          }
        }
      }
      if (denom === 0) return '<td class="matrix-cell text-muted">—</td>';
      const className = success === denom ? "text-success" : "text-danger";
      return `<td class="matrix-cell fw-bold ${className}">${success}/${denom}</td>`;
    })
    .join("");
  return `<tr class="matrix-total"><th scope="row" class="matrix-task">Pass / Total</th>${cells}</tr>`;
}

function renderMatrix(rows) {
  const workflows = matrixWorkflows();
  const { dates, sections } = buildMatrix(rows, workflows);
  const head = document.getElementById("matrix-head");
  const body = document.getElementById("matrix-body");
  const headerCells = dates
    .map((key) => {
      const date = dateParts(key);
      return `<th class="matrix-date"><div>${date.main}</div><div class="fw-normal text-muted">${date.weekday}</div></th>`;
    })
    .join("");
  head.innerHTML = `<tr><th class="matrix-task">Task</th>${headerCells}</tr>`;
  if (dates.length === 0) {
    body.innerHTML =
      '<tr><td class="text-center text-muted py-3">No runs in the selected window.</td></tr>';
    return;
  }
  const parts = [];
  for (const section of sections) {
    parts.push(
      `<tr class="matrix-section"><th colspan="${dates.length + 1}">${escapeHtml(section.workflow.name)}</th></tr>`
    );
    const names = visibleJobNames(section);
    if (names.length === 0) {
      const dashes = dates.map(() => '<td class="matrix-cell text-muted">—</td>').join("");
      parts.push(`<tr><th class="matrix-task text-muted">No jobs to show</th>${dashes}</tr>`);
      continue;
    }
    for (const name of names) {
      const cells = dates.map((key) => matrixCellHtml(section, key, name)).join("");
      parts.push(
        `<tr><th scope="row" class="matrix-task"><span class="task-name" title="${escapeHtml(name)}">${escapeHtml(name)}</span></th>${cells}</tr>`
      );
    }
  }
  parts.push(totalRowHtml(sections, dates));
  body.innerHTML = parts.join("");
}

function renderAll() {
  const rows = filteredRows();
  const selectedRow = ensureSelection(rows);
  renderUpdatedAt();
  renderOverviewBadge(selectedRow);
  renderStats(selectedRow);
  renderOverview(rows);
  renderTestResults(selectedRow);
  renderMatrix(rows);
  renderTrend(rows);
}

function setActiveButton(group, activeButton) {
  for (const button of group.querySelectorAll("button")) {
    button.classList.toggle("active", button === activeButton);
  }
}

function bindEvents() {
  document.getElementById("timezone-select").addEventListener("change", (event) => {
    state.timeZone = event.target.value;
    renderAll();
  });

  document.getElementById("window-buttons").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-days]");
    if (!button) return;
    state.windowDays = Number(button.dataset.days);
    setActiveButton(event.currentTarget, button);
    renderAll();
  });

  document.getElementById("trend-mode").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-mode]");
    if (!button) return;
    state.trendMode = button.dataset.mode;
    setActiveButton(event.currentTarget, button);
    renderTrend(filteredRows());
  });

  document.getElementById("matrix-filter").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-filter]");
    if (!button) return;
    state.matrixWorkflow = button.dataset.filter;
    setActiveButton(event.currentTarget, button);
    renderMatrix(filteredRows());
  });

  document.getElementById("show-passing-jobs").addEventListener("change", (event) => {
    state.showPassingJobs = event.target.checked;
    renderMatrix(filteredRows());
  });

  document.getElementById("overview-body").addEventListener("click", (event) => {
    if (event.target.closest("a")) return;
    const rowElement = event.target.closest("tr[data-run-id]");
    if (!rowElement) return;
    state.selected = {
      workflowFile: rowElement.dataset.workflow,
      runId: Number(rowElement.dataset.runId),
    };
    const rows = filteredRows();
    const selectedRow = findSelectedRow(rows);
    renderOverviewBadge(selectedRow);
    renderStats(selectedRow);
    renderOverview(rows);
    renderTestResults(selectedRow);
  });
}

function applyTheme() {
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const update = () => {
    document.documentElement.setAttribute("data-bs-theme", media.matches ? "dark" : "light");
  };
  update();
  media.addEventListener("change", update);
}

async function loadData() {
  try {
    const response = await fetch("data/nightly-ci.json");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (!data || !Array.isArray(data.workflows)) throw new Error("Invalid data file");
    state.data = data;
    document.getElementById("loading").classList.add("d-none");
    document.getElementById("content").classList.remove("d-none");
    renderAll();
  } catch (error) {
    document.getElementById("loading").classList.add("d-none");
    document.getElementById("load-error").classList.remove("d-none");
    console.error("Failed to load nightly CI data:", error);
  }
}

function init() {
  applyTheme();
  bindEvents();
  loadData();
}

document.addEventListener("DOMContentLoaded", init);
