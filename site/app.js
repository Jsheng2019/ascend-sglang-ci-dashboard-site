"use strict";

const DAY_MS = 24 * 60 * 60 * 1000;
const DEFAULT_WINDOW_DAYS = 7;
const FALLBACK_SERIES_COLOR = "#6c757d";
const WORKFLOW_COLOR_VARS = {
  "nightly-test-npu.yml": "--chart-wf-nightly-test",
  "nightly-pr-test-npu.yml": "--chart-wf-nightly-pr-test",
  "coverage-collection-npu.yml": "--chart-wf-coverage-collection",
  "release-docker-npu-nightly.yml": "--chart-wf-release-docker-nightly",
};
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
const TIME_ZONE_KEY = "npu-dashboard-time-zone";
const GITHUB_STATUS_COLORS = {
  none: "#5cd97b",
  minor: "#ffd43b",
  major: "#ff922b",
  critical: "#ff6b6b",
};
const RESULTS_ORDER = { failure: 0, cancelled: 1, success: 2, skipped: 3 };
const SEVERITY = { failure: 5, cancelled: 4, running: 3, success: 2, skipped: 1, unknown: 0 };
const MATRIX_SYMBOLS = {
  success: { symbol: "✓", className: "text-success", label: "Pass" },
  failure: { symbol: "✗", className: "text-danger fw-bold", label: "Fail" },
  skipped: { symbol: "○", className: "text-muted", label: "Skipped" },
  cancelled: { symbol: "⊘", className: "text-warning", label: "Cancelled" },
  running: { symbol: "⧖", className: "text-info", label: "Running" },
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
  windowDays: DEFAULT_WINDOW_DAYS,
  timeZone: "local",
  selected: null,
  trendMode: "rate",
  matrixWorkflow: "all",
  showPassingJobs: true,
  chart: null,
};

const formatterCache = new Map();

function cssVar(name) {
  if (typeof document === "undefined" || typeof getComputedStyle !== "function") return "";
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

function formatStamp(date, zoneOption) {
  return date.toLocaleString(undefined, { timeZone: zoneOf(zoneOption), timeZoneName: "short" });
}

function dateParts(dateKey) {
  const [year, month, day] = dateKey.split("-").map(Number);
  const weekday = WEEKDAYS[new Date(Date.UTC(year, month - 1, day)).getUTCDay()];
  return { main: `${MONTHS[month - 1]} ${day}`, weekday };
}

function dateCellParts(dateKey) {
  const [, month, day] = dateKey.split("-");
  return { main: `${month}/${day}`, weekday: dateParts(dateKey).weekday };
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

function runEndDate(run) {
  if (typeof run.duration_seconds !== "number" || Number.isNaN(run.duration_seconds)) return null;
  return new Date(runStart(run).getTime() + run.duration_seconds * 1000);
}

function runDurationSeconds(run) {
  if (run.status === "completed") return run.duration_seconds;
  const generated = parseDate(state.data.generated_at);
  if (!generated) return run.duration_seconds;
  return Math.max(0, (generated.getTime() - runStart(run).getTime()) / 1000);
}

function windowStart() {
  const generated = parseDate(state.data.generated_at) || new Date();
  return new Date(generated.getTime() - state.windowDays * DAY_MS);
}

function rowsSince(since) {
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

function filteredRows() {
  return rowsSince(windowStart());
}

function matrixRows() {
  const generated = parseDate(state.data.generated_at) || new Date();
  return rowsSince(new Date(generated.getTime() - 7 * DAY_MS));
}

function workflowIndex(workflow, workflows) {
  const index = workflows.findIndex((item) => item.file === workflow.file);
  return index === -1 ? workflows.length : index;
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
  const groups = groupOverviewRows(rows);
  const fallbackGroup = groups.find((group) => group.primary && hasJobDetails(group.primary.run));
  const fallback = fallbackGroup ? fallbackGroup.primary : null;
  state.selected = fallback ? { workflowFile: fallback.workflow.file, runId: fallback.run.id } : null;
  return fallback;
}

function splitPrimaryRun(runs) {
  const ordered = runs.slice().sort((a, b) => {
    const diff = runStart(b).getTime() - runStart(a).getTime();
    if (diff !== 0) return diff;
    return (b.id || 0) - (a.id || 0);
  });
  const primary = ordered.find((run) => run.status === "completed") || ordered[0] || null;
  return { primary, secondary: ordered.filter((run) => run !== primary) };
}

function groupOverviewRows(rows, workflows) {
  const workflowList = workflows || state.data?.workflows || [];
  const groups = new Map();
  for (const row of rows) {
    const key = `${row.dateKey}|${row.workflow.file}`;
    let group = groups.get(key);
    if (!group) {
      group = { workflow: row.workflow, dateKey: row.dateKey, rows: [] };
      groups.set(key, group);
    }
    group.rows.push(row);
  }
  const result = [];
  for (const group of groups.values()) {
    const byRun = new Map(group.rows.map((row) => [row.run, row]));
    const { primary, secondary } = splitPrimaryRun(group.rows.map((row) => row.run));
    result.push({
      workflow: group.workflow,
      dateKey: group.dateKey,
      primary: primary ? byRun.get(primary) : null,
      secondary: secondary.map((run) => byRun.get(run)),
    });
  }
  return result.sort((a, b) => {
    if (a.dateKey !== b.dateKey) return a.dateKey < b.dateKey ? 1 : -1;
    const order = workflowIndex(a.workflow, workflowList) - workflowIndex(b.workflow, workflowList);
    if (order !== 0) return order;
    const aStart = a.primary ? a.primary.start.getTime() : 0;
    const bStart = b.primary ? b.primary.start.getTime() : 0;
    if (aStart !== bStart) return bStart - aStart;
    return (b.primary?.run.id || 0) - (a.primary?.run.id || 0);
  });
}

function passStats(summary) {
  const success = summary?.success || 0;
  const failure = summary?.failure || 0;
  return { success, failure, denom: success + failure };
}

function runTests(run) {
  const jobs = Array.isArray(run?.jobs) ? run.jobs : [];
  let testsPassed = 0;
  let testsTotal = 0;
  for (const job of jobs) {
    if (!["success", "failure", "timed_out"].includes(job.conclusion)) continue;
    // A job without a Test Summary counts as one test, as on the server.
    testsPassed +=
      job.tests_total != null ? job.tests_passed || 0 : job.conclusion === "success" ? 1 : 0;
    testsTotal += job.tests_total != null ? job.tests_total : 1;
  }
  const counted = jobs.some((job) => job.tests_total != null);
  return counted ? { passed: testsPassed, total: testsTotal } : null;
}

function passRateStats(run) {
  const tests = runTests(run);
  if (tests && tests.total > 0) return { passed: tests.passed, total: tests.total, unit: "tests" };
  const stats = passStats(run?.summary);
  return { passed: stats.success, total: stats.denom, unit: "jobs" };
}

function rateTextClass(percent) {
  if (percent > 90) return "text-success";
  if (percent >= 70) return "text-warning-emphasis";
  return "text-danger";
}

function rateColor(percent) {
  if (percent > 90) return cssVar("--color-success") || "#198754";
  if (percent >= 70) return cssVar("--color-rate-mid") || "#cc9a06";
  return cssVar("--color-danger") || "#dc3545";
}

function passRateText(run) {
  const stats = passRateStats(run);
  if (stats.total === 0) return { text: "—", className: "text-muted", title: null, stats };
  const percent = Math.round((stats.passed / stats.total) * 100);
  return {
    text: `${percent}%`,
    className: rateTextClass(percent),
    title: `${stats.passed}/${stats.total} ${stats.unit} passed`,
    stats,
  };
}

function median(values) {
  const sorted = values.slice().sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function durationMedians(rows) {
  const durationsByWorkflow = new Map();
  for (const row of rows) {
    if (row.run.status !== "completed" || row.run.duration_seconds == null) continue;
    const list = durationsByWorkflow.get(row.workflow.file) || [];
    list.push(row.run.duration_seconds);
    durationsByWorkflow.set(row.workflow.file, list);
  }
  const medians = new Map();
  for (const [file, durations] of durationsByWorkflow) {
    if (durations.length >= 3) medians.set(file, median(durations));
  }
  return medians;
}

function simplifyJobName(name, prefix) {
  const raw = String(name ?? "");
  let base = raw;
  let label = "";
  if (raw.includes(" (")) {
    const index = raw.lastIndexOf(" (");
    base = raw.slice(0, index);
    let inner = raw.slice(index + 2);
    if (inner.endsWith(")")) inner = inner.slice(0, -1);
    const cut = inner.indexOf(" / ");
    const kept = cut === -1 ? inner : inner.slice(0, cut);
    label = kept
      .split(",")
      .map((token) => token.trim())
      .filter((token) => token && !token.endsWith("..."))
      .join(", ");
  }
  let segments = base.split(" / ");
  if (prefix !== undefined && segments[0] === prefix) segments = segments.slice(1);
  const kept = [];
  for (const segment of segments) {
    if (segment === "run") continue;
    if (kept.length > 0 && segment === kept[kept.length - 1]) continue;
    kept.push(segment);
  }
  const main = kept[0] || "";
  const detailParts = kept.slice(1);
  if (label) detailParts.push(`(${label})`);
  return { main, detail: detailParts.join(" / ") };
}

function workflowPrefix(runs) {
  let prefix;
  let seen = false;
  for (const run of runs || []) {
    for (const job of run.jobs || []) {
      const segments = String(job.name ?? "").split(" / ");
      if (segments.length < 2) return undefined;
      if (!seen) {
        prefix = segments[0];
        seen = true;
      } else if (segments[0] !== prefix) {
        return undefined;
      }
    }
  }
  return seen ? prefix : undefined;
}

function jobLabelHtml(name, prefix, extraTitle) {
  const raw = String(name ?? "");
  const { main, detail } = simplifyJobName(raw, prefix);
  const title = extraTitle ? `${raw} — ${extraTitle}` : raw;
  const detailHtml = detail ? `<span class="job-label-detail">${escapeHtml(detail)}</span>` : "";
  return `<span class="job-label" title="${escapeHtml(title)}"><span class="job-label-main">${escapeHtml(main)}</span>${detailHtml}</span>`;
}

function parseCronNumber(value, max) {
  if (!/^\d{1,2}$/.test(value)) return null;
  const number = Number(value);
  return number >= 0 && number <= max ? number : null;
}

function formatSchedule(crons, zoneOption) {
  if (!Array.isArray(crons) || crons.length === 0) return null;
  const times = [];
  let cadence = "daily";
  for (const cron of crons) {
    const fields = String(cron ?? "").trim().split(/\s+/);
    if (fields.length !== 5 || fields[3] !== "*" || fields[4] !== "*") return null;
    const step = /^\*\/(\d{1,2})$/.exec(fields[2]);
    if (step) {
      const days = Number(step[1]);
      if (days < 1 || days > 31) return null;
      cadence = days === 1 ? "daily" : `every ${days} days`;
    } else if (fields[2] !== "*") return null;
    const minute = parseCronNumber(fields[0], 59);
    if (minute === null) return null;
    const hours = fields[1].split(",").map((part) => parseCronNumber(part, 23));
    if (hours.some((hour) => hour === null)) return null;
    for (const hour of hours) times.push({ hour, minute });
  }
  const today = dateKeyInZone(new Date(), zoneOption).split("-").map(Number);
  const timeFormatter = formatterFor(zoneOption, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const formatted = times.map(({ hour, minute }) => {
    const date = new Date(Date.UTC(today[0], today[1] - 1, today[2], hour, minute));
    const parts = timeFormatter.formatToParts(date);
    const value = (type) => parts.find((part) => part.type === type).value;
    return `${value("hour")}:${value("minute")}`;
  });
  formatted.sort();
  const zoneName = new Intl.DateTimeFormat("en-US", {
    timeZone: zoneOf(zoneOption),
    timeZoneName: "shortOffset",
  })
    .formatToParts(new Date())
    .find((part) => part.type === "timeZoneName").value;
  return `${formatted.join(" & ")} ${zoneName} ${cadence}`;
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

function durationCellHtml(run, medianValue, zoneOption) {
  const text = formatDuration(runDurationSeconds(run));
  const started = formatStamp(runStart(run), zoneOption);
  if (run.status !== "completed") {
    const title = `Total duration ${text}\nStarted ${started}\nStill running as of the last refresh`;
    return `<td class="text-center duration-cell text-primary" title="${escapeHtml(title)}">${escapeHtml(text)} <i class="bi bi-hourglass-split"></i></td>`;
  }
  const end = runEndDate(run);
  let title = `Total duration ${text}\nStarted ${started}\nFinished ${end ? formatStamp(end, zoneOption) : "—"}`;
  let className = "text-muted";
  let icon = "";
  if (medianValue != null && medianValue > 0 && run.duration_seconds != null && run.duration_seconds >= medianValue * 1.5) {
    className = "text-warning-emphasis fw-semibold";
    icon = ' <i class="bi bi-clock-history"></i>';
    title += `\n${(run.duration_seconds / medianValue).toFixed(1)}× the ${formatDuration(medianValue)} median of this window`;
  }
  return `<td class="text-center duration-cell ${className}" title="${escapeHtml(title)}">${escapeHtml(text)}${icon}</td>`;
}

function runCellHtml(group) {
  const run = group.primary.run;
  const primaryLink = `<a href="${escapeHtml(run.html_url)}" target="_blank" rel="noopener noreferrer" class="text-decoration-none ms-1"><small>#${escapeHtml(run.run_number)}</small></a>`;
  let html = `${runIcon(run)}${primaryLink}`;
  if (group.secondary.length > 0) {
    const others = group.secondary.map((row) => {
      const other = row.run;
      return `${runIcon(other)}<a class="run-other ms-1" href="${escapeHtml(other.html_url)}" data-run-id="${escapeHtml(other.id)}" title="Show the jobs of run #${escapeHtml(other.run_number)}">#${escapeHtml(other.run_number)}</a>`;
    });
    html += `<div class="run-others small" title="Other runs on this date">${others.join("  ")}</div>`;
  }
  return `<td class="text-center">${html}</td>`;
}

function renderUpdatedAt() {
  const element = document.getElementById("updated-at");
  const generated = parseDate(state.data.generated_at);
  if (!generated) {
    element.textContent = "Updated time unavailable";
    return;
  }
  element.textContent = formatStamp(generated, state.timeZone);
}

function restoreTimeZone() {
  const select = document.getElementById("timezone-select");
  const localName = new Intl.DateTimeFormat("en-US", { timeZoneName: "short" })
    .formatToParts(new Date())
    .find((part) => part.type === "timeZoneName")?.value;
  if (localName) select.querySelector('option[value="local"]').textContent = `Local time (${localName})`;
  let saved = null;
  try {
    saved = localStorage.getItem(TIME_ZONE_KEY);
  } catch (error) {
    saved = null;
  }
  if (saved && [...select.options].some((option) => option.value === saved)) {
    state.timeZone = saved;
    select.value = saved;
  }
}

async function loadGitHubStatus() {
  const dot = document.getElementById("github-status-dot");
  try {
    const response = await fetch("https://www.githubstatus.com/api/v2/status.json");
    if (!response.ok) return;
    const status = (await response.json()).status || {};
    const color = GITHUB_STATUS_COLORS[status.indicator];
    if (!color) return;
    dot.style.color = color;
    dot.classList.remove("d-none");
  } catch (error) {
    // The GitHub Status link still works; a failed check says nothing about GitHub itself.
  }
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

function setStatHtml(id, html, className, title) {
  const element = document.getElementById(id);
  element.innerHTML = html;
  element.className = "fs-4" + (className ? ` ${className}` : "");
  if (title) element.title = title;
  else element.removeAttribute("title");
}

function renderStats(row) {
  const run = row?.run;
  if (!run) {
    for (const id of STAT_IDS) setStatHtml(id, "—", "text-muted");
    return;
  }
  if (!Array.isArray(run.jobs)) {
    for (const id of STAT_IDS) setStatHtml(id, escapeHtml("Job details unavailable"), "stat-unavailable text-muted");
    return;
  }
  const summary = run.summary || {};
  const { success, failure, denom } = passStats(summary);
  const skipped = (summary.cancelled || 0) + (summary.skipped || 0);
  const rate = passRateText(run);
  const tests = runTests(run);
  const testsCounted = tests && tests.total > 0;
  setStatHtml(
    "stat-jobs-passed",
    denom > 0
      ? `<span class="text-success">${success}</span><span class="text-muted fs-6">/${denom}</span>`
      : '<span class="text-muted">—</span>',
    ""
  );
  setStatHtml("stat-failed", String(failure), "text-danger");
  setStatHtml(
    "stat-skip-cncl",
    skipped > 0 ? String(skipped) : "—",
    skipped > 0 ? "text-secondary" : "text-muted"
  );
  setStatHtml(
    "stat-tests-passed",
    testsCounted
      ? `<span class="text-success">${tests.passed}</span><span class="text-muted fs-6">/${tests.total}</span>`
      : "—",
    ""
  );
  setStatHtml(
    "stat-pass-rate",
    run.status !== "completed" ? "running" : rate.stats.total > 0 ? rate.text : "—",
    run.status !== "completed" ? "text-warning" : rate.stats.total > 0 ? rate.className : "text-muted",
    rate.stats.total > 0 ? rate.title : null
  );
  const start = runStart(run);
  const end = runEndDate(run);
  const durationTitle =
    run.status !== "completed"
      ? `Started ${formatStamp(start, state.timeZone)} Still running as of the last refresh`
      : `Started ${formatStamp(start, state.timeZone)} Finished ${end ? formatStamp(end, state.timeZone) : "—"}`;
  setStatHtml("stat-duration", formatDuration(runDurationSeconds(run)), "");
  document.getElementById("stat-duration").parentElement.title = durationTitle;
}

function overviewRowHtml(group, date, rowspan, medians) {
  const { workflow, primary, secondary } = group;
  const run = primary.run;
  const summary = run.summary || {};
  const { success, failure, denom } = passStats(summary);
  const skipped = (summary.cancelled || 0) + (summary.skipped || 0);
  const rate = passRateText(run);
  const tests = runTests(run);
  const rateTitle = `${rate.stats.passed}/${rate.stats.total} ${rate.stats.unit} passed`;
  const selected =
    state.selected &&
    state.selected.workflowFile === workflow.file &&
    (state.selected.runId === run.id || secondary.some((row) => row.run.id === state.selected.runId));
  const cells = [];
  if (rowspan > 0) {
    cells.push(
      `<td rowspan="${rowspan}" class="overview-date"><strong>${date.main}</strong> <span class="text-muted">${date.weekday}</span></td>`
    );
  }
  const scheduleText = formatSchedule(workflow.schedule, state.timeZone);
  const infoIcon = scheduleText ? ' <i class="bi bi-info-circle text-muted"></i>' : "";
  const workflowTitle = scheduleText ? ` title="${escapeHtml(`Schedule: ${scheduleText}.`)}"` : "";
  cells.push(`<td class="overview-workflow"${workflowTitle}>${escapeHtml(workflow.name)}${infoIcon}</td>`);
  if (!Array.isArray(run.jobs)) {
    cells.push('<td colspan="3" class="text-center text-muted small">Job details unavailable</td>');
  } else {
    cells.push(
      `<td class="text-center"><span class="text-success">${success}</span>/<span class="text-muted">${denom}</span></td>`
    );
    cells.push(
      `<td class="text-center">${failure > 0 ? `<span class="text-danger fw-bold">${failure}</span>` : '<span class="text-muted">0</span>'}</td>`
    );
    cells.push(
      `<td class="text-center">${skipped > 0 ? `<span class="text-muted">${skipped}</span>` : '<span class="text-muted">—</span>'}</td>`
    );
  }
  cells.push(
    `<td class="text-center">${
      tests && tests.total > 0
        ? `<span class="text-success">${tests.passed}</span>/<span class="text-muted">${tests.total}</span>`
        : '<span class="text-muted">—</span>'
    }</td>`
  );
  if (run.status !== "completed") {
    const badge = STATUS_BADGES.running;
    cells.push(
      `<td class="text-center" title="${rateTitle}"><strong class=""><span class="badge status-badge ${badge.className}">${badge.label}</span></strong></td>`
    );
  } else if (rate.stats.total === 0) {
    cells.push('<td class="text-center"><span class="text-muted">—</span></td>');
  } else {
    cells.push(
      `<td class="text-center" title="${rateTitle}"><strong class="${rate.className}">${rate.text}</strong></td>`
    );
  }
  cells.push(durationCellHtml(run, medians.get(workflow.file), state.timeZone));
  cells.push(runCellHtml(group));
  const rowClass = selected ? "run-row selected" : "run-row";
  return `<tr class="${rowClass}" data-workflow="${escapeHtml(workflow.file)}" data-run-id="${escapeHtml(run.id)}">${cells.join("")}</tr>`;
}

function renderOverview(rows) {
  const groups = groupOverviewRows(rows);
  const medians = durationMedians(rows);
  const body = document.getElementById("overview-body");
  const html = [];
  let index = 0;
  while (index < groups.length) {
    let end = index;
    while (end < groups.length && groups[end].dateKey === groups[index].dateKey) end += 1;
    const dateGroups = groups.slice(index, end);
    const date = dateCellParts(dateGroups[0].dateKey);
    dateGroups.forEach((group, offset) => {
      html.push(overviewRowHtml(group, date, offset === 0 ? dateGroups.length : 0, medians));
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

function jobRowHtml(job, prefix) {
  const category = jobCategory(job);
  const badge = jobStatusBadge(job);
  const labels = (job.runner_labels || []).join(", ") || job.runner_name || "";
  const duration =
    job.status !== "completed"
      ? `<span class="text-primary"><i class="bi bi-hourglass-split me-1"></i>${formatDuration(job.duration_seconds)}</span>`
      : formatDuration(job.duration_seconds);
  const log = job.html_url
    ? `<a href="${escapeHtml(job.html_url)}" target="_blank" rel="noopener noreferrer" class="log-link" title="View log" aria-label="View log"><i class="bi bi-box-arrow-up-right"></i></a>`
    : "—";
  const rowClass = category === "failure" ? ' class="row-failed"' : "";
  return `<tr${rowClass}>
    <td>${jobLabelHtml(job.name || "", prefix, labels)}</td>
    <td><span class="badge status-badge ${badge.className}">${badge.label}</span></td>
    <td>${duration}</td>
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
  const prefix = workflowPrefix(row.workflow.runs || []);
  const jobs = run.jobs.slice().sort(compareJobs);
  const passed = jobs.filter((job) => jobCategory(job) === "success").length;
  badge.textContent = `${passed}/${jobs.length} passed`;
  body.innerHTML =
    jobs.map((job) => jobRowHtml(job, prefix)).join("") ||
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
    let passed = 0;
    let total = 0;
    for (const row of dayRows) {
      const stats = passRateStats(row.run);
      passed += stats.passed;
      total += stats.total;
    }
    return total === 0 ? null : Math.round((passed / total) * 1000) / 10;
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

function workflowColor(workflow) {
  const name = workflow ? WORKFLOW_COLOR_VARS[workflow.file] : undefined;
  return (name && cssVar(name)) || FALLBACK_SERIES_COLOR;
}

function renderTrend(rows) {
  document.getElementById("trend-window").innerHTML = `<i class="bi bi-calendar3"></i> Last ${state.windowDays} days`;
  if (typeof Chart === "undefined") return;
  const dates = trendDates(rows);
  const labels = dates.map((key) => dateParts(key).main);
  const isRate = state.trendMode === "rate";
  const datasets = state.data.workflows.map((workflow) => {
    const color = workflowColor(workflow);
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
                .map((item) => ({
                  ...item,
                  fillStyle:
                    chart.data.datasets[item.datasetIndex]?.borderColor || FALLBACK_SERIES_COLOR,
                })),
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
  const dark = document.documentElement.getAttribute("data-bs-theme") === "dark";
  Chart.defaults.color = dark ? "#adb5bd" : "#666";
  Chart.defaults.borderColor = dark ? "rgba(255, 255, 255, 0.15)" : "rgba(0, 0, 0, 0.1)";
  if (state.chart) state.chart.destroy();
  state.chart = new Chart(document.getElementById("trend-chart"), config);
}

function matrixFilters(workflows) {
  return [
    { value: "all", label: "All" },
    ...(workflows || []).map((workflow) => ({
      value: workflow.file,
      label: workflow.label || workflow.name || workflow.file,
    })),
  ];
}

function matrixFilterValue(workflows, selected) {
  if (selected === "all") return "all";
  return (workflows || []).some((workflow) => workflow.file === selected) ? selected : "all";
}

function renderMatrixFilter() {
  const container = document.getElementById("matrix-filter");
  if (!container) return;
  const workflows = state.data?.workflows || [];
  state.matrixWorkflow = matrixFilterValue(workflows, state.matrixWorkflow);
  container.innerHTML = matrixFilters(workflows)
    .map(({ value, label }) => {
      const active = value === state.matrixWorkflow ? " active" : "";
      return `<button type="button" class="btn btn-outline-secondary${active}" data-filter="${escapeHtml(value)}">${escapeHtml(label)}</button>`;
    })
    .join("");
}

function matrixWorkflows() {
  const workflows = state.data?.workflows || [];
  state.matrixWorkflow = matrixFilterValue(workflows, state.matrixWorkflow);
  if (state.matrixWorkflow === "all") return workflows.slice();
  return workflows.filter((workflow) => workflow.file === state.matrixWorkflow);
}

function jobLabel(name, prefix) {
  const { main, detail } = simplifyJobName(name, prefix);
  const label = [main, detail].filter(Boolean).join(" ");
  return label || String(name ?? "");
}

function buildMatrix(rows, workflows) {
  const dateSet = new Set();
  const sections = [];
  for (const workflow of workflows) {
    const workflowRows = rows.filter((row) => row.workflow === workflow);
    for (const row of workflowRows) dateSet.add(row.dateKey);
    const prefix = workflowPrefix(workflow.runs || []);
    const cells = new Map();
    const labels = new Set();
    const labelNames = new Map();
    for (const row of workflowRows) {
      if (!Array.isArray(row.run.jobs)) continue;
      for (const job of row.run.jobs) {
        const rawName = job.name || "(unnamed job)";
        const label = jobLabel(rawName, prefix);
        labels.add(label);
        if (!labelNames.has(label)) labelNames.set(label, rawName);
        const category = jobCategory(job);
        let byLabel = cells.get(row.dateKey);
        if (!byLabel) {
          byLabel = new Map();
          cells.set(row.dateKey, byLabel);
        }
        const existing = byLabel.get(label);
        if (!existing || SEVERITY[category] > SEVERITY[existing.category]) {
          byLabel.set(label, { category, job });
        }
      }
    }
    sections.push({ workflow, prefix, cells, labels, labelNames });
  }
  return { dates: Array.from(dateSet).sort().reverse(), sections };
}

function visibleJobLabels(section) {
  const labels = Array.from(section.labels).sort((a, b) => a.localeCompare(b));
  if (state.showPassingJobs) return labels;
  return labels.filter((label) => {
    for (const byLabel of section.cells.values()) {
      const entry = byLabel.get(label);
      if (entry && entry.category !== "success") return true;
    }
    return false;
  });
}

function matrixCellHtml(section, dateKey, label) {
  const entry = section.cells.get(dateKey)?.get(label);
  if (!entry) return '<td class="matrix-cell"><small class="text-muted">—</small></td>';
  if (entry.category === "failure") {
    if (entry.job.html_url) {
      return `<td class="matrix-cell"><a href="${escapeHtml(entry.job.html_url)}" target="_blank" rel="noopener noreferrer" class="text-danger fw-bold text-decoration-none" title="Fail — click for logs">✗</a></td>`;
    }
    return '<td class="matrix-cell"><span class="text-danger fw-bold" title="Fail">✗</span></td>';
  }
  const info = MATRIX_SYMBOLS[entry.category];
  if (!info) return '<td class="matrix-cell"><small class="text-muted">—</small></td>';
  return `<td class="matrix-cell"><span class="${info.className}" title="${info.label}">${info.symbol}</span></td>`;
}

function totalRowHtml(sections, dates) {
  const cells = dates
    .map((dateKey) => {
      let success = 0;
      let denom = 0;
      for (const section of sections) {
        const byLabel = section.cells.get(dateKey);
        if (!byLabel) continue;
        for (const entry of byLabel.values()) {
          if (entry.category === "success") {
            success += 1;
            denom += 1;
          } else if (entry.category === "failure") {
            denom += 1;
          }
        }
      }
      if (denom === 0) return '<td class="matrix-cell text-center text-muted">—</td>';
      const className = success === denom ? "text-success" : "text-danger";
      return `<td class="matrix-cell text-center ${className}">${success}/${denom}</td>`;
    })
    .join("");
  return `<tr class="table-light fw-bold matrix-total"><td class="matrix-task">Pass / Total</td>${cells}</tr>`;
}

function renderMatrix() {
  const workflows = matrixWorkflows();
  const { dates, sections } = buildMatrix(matrixRows(), workflows);
  const head = document.getElementById("matrix-head");
  const body = document.getElementById("matrix-body");
  const headerCells = dates
    .map((key) => {
      const date = dateCellParts(key);
      return `<th class="text-center matrix-date"><div>${date.main}</div><div class="text-muted fw-normal">${date.weekday}</div></th>`;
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
    const scheduleText = formatSchedule(section.workflow.schedule, state.timeZone);
    const scheduleSpan = scheduleText
      ? ` <span class="text-muted fw-normal small">· Schedule: ${escapeHtml(scheduleText)}.</span>`
      : "";
    parts.push(
      `<tr class="wf-section-header"><td colspan="${dates.length + 1}">${escapeHtml(section.workflow.name)}${scheduleSpan}</td></tr>`
    );
    const labels = visibleJobLabels(section);
    if (labels.length === 0) {
      const dashes = dates.map(() => '<td class="matrix-cell"><small class="text-muted">—</small></td>').join("");
      parts.push(`<tr><td class="matrix-task text-muted">No jobs to show</td>${dashes}</tr>`);
      continue;
    }
    for (const label of labels) {
      const cells = dates.map((key) => matrixCellHtml(section, key, label)).join("");
      const rawName = section.labelNames.get(label) || label;
      parts.push(
        `<tr><td class="matrix-task">${jobLabelHtml(rawName, section.prefix)}</td>${cells}</tr>`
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
  renderMatrixFilter();
  renderMatrix();
  renderTrend(rows);
}

function setActiveButton(group, activeButton) {
  for (const button of group.querySelectorAll("button")) {
    button.classList.toggle("active", button === activeButton);
  }
}

function selectRun(workflowFile, runId) {
  state.selected = { workflowFile, runId };
  const rows = filteredRows();
  const selectedRow = findSelectedRow(rows);
  renderOverviewBadge(selectedRow);
  renderStats(selectedRow);
  renderOverview(rows);
  renderTestResults(selectedRow);
}

function bindEvents() {
  document.getElementById("timezone-select").addEventListener("change", (event) => {
    state.timeZone = event.target.value;
    try {
      localStorage.setItem(TIME_ZONE_KEY, state.timeZone);
    } catch (error) {
      // The choice still applies to this visit when storage is unavailable.
    }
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
    renderMatrix();
  });

  document.getElementById("show-passing-jobs").addEventListener("change", (event) => {
    state.showPassingJobs = event.target.checked;
    renderMatrix();
  });

  document.getElementById("overview-body").addEventListener("click", (event) => {
    const other = event.target.closest("a.run-other");
    if (other) {
      event.preventDefault();
      const rowElement = other.closest("tr[data-run-id]");
      if (!rowElement) return;
      selectRun(rowElement.dataset.workflow, Number(other.dataset.runId));
      return;
    }
    if (event.target.closest("a")) return;
    const rowElement = event.target.closest("tr[data-run-id]");
    if (!rowElement) return;
    selectRun(rowElement.dataset.workflow, Number(rowElement.dataset.runId));
  });
}

function applyTheme() {
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const update = () => {
    document.documentElement.setAttribute("data-bs-theme", media.matches ? "dark" : "light");
    if (state.data) renderTrend(filteredRows());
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
  restoreTimeZone();
  applyTheme();
  bindEvents();
  loadGitHubStatus();
  loadData();
}

if (typeof document !== "undefined") {
  document.addEventListener("DOMContentLoaded", init);
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    simplifyJobName,
    workflowPrefix,
    jobLabelHtml,
    formatSchedule,
    splitPrimaryRun,
    groupOverviewRows,
    dateCellParts,
    jobLabel,
    runTests,
    passRateStats,
    passRateText,
    matrixFilters,
    matrixFilterValue,
    workflowColor,
    DEFAULT_WINDOW_DAYS,
  };
}
