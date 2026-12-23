"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {
  simplifyJobName,
  workflowPrefix,
  jobLabelHtml,
  formatSchedule,
  splitPrimaryRun,
  groupOverviewRows,
  runTests,
  passRateStats,
  passRateText,
  matrixFilters,
  matrixFilterValue,
  workflowColor,
  DEFAULT_WINDOW_DAYS,
} = require("../site/app.js");

test("simplifyJobName drops prefix and run segment", () => {
  assert.deepEqual(simplifyJobName("pr-test-npu / extra-b-test-1-npu-a3 / run (0)", "pr-test-npu"), {
    main: "extra-b-test-1-npu-a3",
    detail: "(0)",
  });
});

test("simplifyJobName collapses repeated segment", () => {
  assert.deepEqual(simplifyJobName("nightly-test-1-npu-a3 / nightly-test-1-npu-a3 (0)"), {
    main: "nightly-test-1-npu-a3",
    detail: "(0)",
  });
});

test("simplifyJobName keeps trailing segment as detail", () => {
  assert.deepEqual(
    simplifyJobName("pr-test-npu / sgl-router-build-aarch64 / Build sgl-router", "pr-test-npu"),
    { main: "sgl-router-build-aarch64", detail: "Build sgl-router" }
  );
});

test("simplifyJobName cleans matrix label", () => {
  assert.deepEqual(
    simplifyJobName(
      "multi-node-poc (glm_5_3_flash_w8a8_1p1d_16p_gpqa, 1, 1, 1, test/registered/npu/accuracy/glm5_3/te... / glm_5_3_flash_w8a8_1p1d_16p_gpqa"
    ),
    { main: "multi-node-poc", detail: "(glm_5_3_flash_w8a8_1p1d_16p_gpqa, 1, 1, 1)" }
  );
});

test("simplifyJobName leaves plain name alone", () => {
  assert.deepEqual(simplifyJobName("check-all-jobs"), { main: "check-all-jobs", detail: "" });
});

test("workflowPrefix returns shared first segment", () => {
  const runs = [
    { jobs: [{ name: "pr-test-npu / set-image-config" }, { name: "pr-test-npu / extra-b-test-1-npu-a3 / run (0)" }] },
  ];
  assert.equal(workflowPrefix(runs), "pr-test-npu");
});

test("workflowPrefix returns undefined without shared first segment", () => {
  const runs = [{ jobs: [{ name: "wf-a / job" }, { name: "wf-b / job" }] }];
  assert.equal(workflowPrefix(runs), undefined);
});

test("workflowPrefix returns undefined for names without separator", () => {
  const runs = [{ jobs: [{ name: "set-image-config" }, { name: "nightly-test-1-npu-a3 / run (0)" }] }];
  assert.equal(workflowPrefix(runs), undefined);
});

test("formatSchedule converts a single daily cron to Asia/Shanghai", () => {
  assert.equal(formatSchedule(["0 16 * * *"], "Asia/Shanghai"), "00:00 GMT+8 daily");
});

test("formatSchedule converts multiple hours and sorts them", () => {
  assert.equal(formatSchedule(["0 8,20 * * *"], "Asia/Shanghai"), "04:00 & 16:00 GMT+8 daily");
});

test("formatSchedule returns null for non-daily cron", () => {
  assert.equal(formatSchedule(["0 8 * * 1"], "Asia/Shanghai"), null);
  assert.equal(formatSchedule(["0 20 */2 * *"], "Asia/Shanghai"), "04:00 GMT+8 every 2 days");
  assert.equal(formatSchedule(["0 20 */1 * *"], "UTC"), "20:00 GMT+0 daily");
  assert.equal(formatSchedule(["0 20 */0 * *"], "UTC"), null);
  assert.equal(formatSchedule(["0 20 1,15 * *"], "UTC"), null);
  assert.equal(formatSchedule(["*/5 * * * *"], "Asia/Shanghai"), null);
});

test("splitPrimaryRun prefers a completed run over a newer running run", () => {
  const completed = { id: 1, status: "completed", run_started_at: "2026-12-21T01:00:00Z" };
  const running = { id: 2, status: "in_progress", run_started_at: "2026-12-21T05:00:00Z" };
  const result = splitPrimaryRun([completed, running]);
  assert.equal(result.primary, completed);
  assert.deepEqual(result.secondary, [running]);
});

test("splitPrimaryRun uses the only running run when none completed", () => {
  const running = { id: 3, status: "in_progress", run_started_at: "2026-12-21T05:00:00Z" };
  const result = splitPrimaryRun([running]);
  assert.equal(result.primary, running);
  assert.deepEqual(result.secondary, []);
});

test("splitPrimaryRun orders secondary runs newest first", () => {
  const oldest = { id: 1, status: "completed", run_started_at: "2026-12-21T01:00:00Z" };
  const middle = { id: 2, status: "completed", run_started_at: "2026-12-21T02:00:00Z" };
  const newest = { id: 3, status: "completed", run_started_at: "2026-12-21T03:00:00Z" };
  const result = splitPrimaryRun([middle, oldest, newest]);
  assert.equal(result.primary, newest);
  assert.deepEqual(result.secondary, [middle, oldest]);
});

test("groupOverviewRows groups by date and workflow with primary and secondary runs", () => {
  const workflow = { file: "nightly-pr-test-npu.yml", name: "Nightly PR Test (NPU)" };
  const otherWorkflow = { file: "nightly-test-npu.yml", name: "Nightly Test (NPU)" };
  const makeRow = (run, dateKey = "2026-12-22") => ({
    workflow,
    run,
    start: new Date(run.run_started_at),
    dateKey,
  });
  const completed = { id: 1, status: "completed", run_started_at: "2026-12-22T01:00:00Z" };
  const running = { id: 2, status: "in_progress", run_started_at: "2026-12-22T05:00:00Z" };
  const other = { id: 3, status: "completed", run_started_at: "2026-12-22T02:00:00Z" };
  const otherRow = {
    workflow: otherWorkflow,
    run: other,
    start: new Date(other.run_started_at),
    dateKey: "2026-12-22",
  };
  const groups = groupOverviewRows([makeRow(completed), makeRow(running), otherRow]);
  assert.equal(groups.length, 2);
  const prGroup = groups.find((group) => group.workflow === workflow);
  assert.equal(prGroup.primary.run, completed);
  assert.deepEqual(
    prGroup.secondary.map((row) => row.run),
    [running]
  );
  assert.equal(groups.find((group) => group.workflow === otherWorkflow).primary.run, other);
});

test("groupOverviewRows orders workflows as in the data", () => {
  const workflows = [
    { file: "nightly-test-npu.yml", name: "Nightly Test (NPU)" },
    { file: "nightly-pr-test-npu.yml", name: "Nightly PR Test (NPU)" },
    { file: "coverage-collection-npu.yml", name: "Coverage Collection (NPU)" },
    { file: "release-docker-npu-nightly.yml", name: "Release Docker Images Nightly (NPU)" },
  ];
  const rows = workflows
    .slice()
    .reverse()
    .map((workflow, index) => ({
      workflow,
      run: { id: index + 1, status: "completed", run_started_at: "2026-12-22T01:00:00Z" },
      start: new Date("2026-12-22T01:00:00Z"),
      dateKey: "2026-12-22",
    }));
  const groups = groupOverviewRows(rows, workflows);
  assert.deepEqual(
    groups.map((group) => group.workflow.file),
    workflows.map((workflow) => workflow.file)
  );
});

test("default window is 7 days", () => {
  assert.equal(DEFAULT_WINDOW_DAYS, 7);
  const html = fs.readFileSync(path.join(__dirname, "..", "site", "index.html"), "utf8");
  assert.match(html, /<button[^>]*class="[^"]*\bactive\b[^"]*"[^>]*data-days="7"/);
  assert.doesNotMatch(html, /<button[^>]*class="[^"]*\bactive\b[^"]*"[^>]*data-days="30"/);
});

test("runTests sums test counts from job summaries", () => {
  const run = {
    jobs: [
      { conclusion: "success", tests_passed: 90, tests_total: 100 },
      { conclusion: "failure", tests_passed: 7, tests_total: 10 },
      { conclusion: "timed_out", tests_passed: 0, tests_total: 5 },
    ],
  };
  assert.deepEqual(runTests(run), { passed: 97, total: 115 });
});

test("runTests counts a job without test counts as one test", () => {
  const run = {
    jobs: [
      { conclusion: "success", tests_passed: 10, tests_total: 20 },
      { conclusion: "success" },
      { conclusion: "failure" },
      { conclusion: "timed_out" },
    ],
  };
  assert.deepEqual(runTests(run), { passed: 11, total: 23 });
});

test("runTests excludes skipped and cancelled jobs", () => {
  const run = {
    jobs: [
      { conclusion: "success", tests_passed: 5, tests_total: 5 },
      { conclusion: "skipped", tests_passed: 0, tests_total: 10 },
      { conclusion: "cancelled", tests_passed: 0, tests_total: 10 },
      { conclusion: "skipped" },
      { conclusion: "cancelled" },
    ],
  };
  assert.deepEqual(runTests(run), { passed: 5, total: 5 });
});

test("runTests returns null when no job has test counts", () => {
  assert.equal(runTests({ jobs: [{ conclusion: "success" }, { conclusion: "failure" }] }), null);
  assert.equal(runTests({ jobs: [] }), null);
  assert.equal(runTests({}), null);
});

test("runTests zero counts add nothing", () => {
  const mixed = {
    jobs: [
      { conclusion: "success", tests_passed: 0, tests_total: 0 },
      { conclusion: "failure", tests_passed: 0, tests_total: 0 },
      { conclusion: "success" },
    ],
  };
  assert.deepEqual(runTests(mixed), { passed: 1, total: 1 });
  const allZero = {
    jobs: [
      { conclusion: "success", tests_passed: 0, tests_total: 0 },
      { conclusion: "failure", tests_passed: 0, tests_total: 0 },
    ],
  };
  assert.deepEqual(runTests(allZero), { passed: 0, total: 0 });
});

test("passRateStats prefers tests when a run has test counts", () => {
  const run = {
    summary: { success: 1, failure: 1 },
    jobs: [
      { conclusion: "success", tests_passed: 90, tests_total: 100 },
      { conclusion: "failure", tests_passed: 5, tests_total: 10 },
    ],
  };
  assert.deepEqual(passRateStats(run), { passed: 95, total: 110, unit: "tests" });
  const rate = passRateText(run);
  assert.equal(rate.text, "86%");
  assert.equal(rate.className, "text-warning-emphasis");
  assert.equal(rate.title, "95/110 tests passed");
});

test("passRateStats falls back to jobs without test counts", () => {
  const run = {
    summary: { success: 3, failure: 1 },
    jobs: [{ conclusion: "success" }, { conclusion: "failure" }],
  };
  assert.deepEqual(passRateStats(run), { passed: 3, total: 4, unit: "jobs" });
  const rate = passRateText(run);
  assert.equal(rate.text, "75%");
  assert.equal(rate.title, "3/4 jobs passed");
});

test("passRateStats falls back to jobs when test totals are zero", () => {
  const run = {
    summary: { success: 2, failure: 0 },
    jobs: [
      { conclusion: "success", tests_passed: 0, tests_total: 0 },
      { conclusion: "success", tests_passed: 0, tests_total: 0 },
    ],
  };
  assert.deepEqual(passRateStats(run), { passed: 2, total: 2, unit: "jobs" });
  assert.equal(passRateText(run).title, "2/2 jobs passed");
});

test("matrixFilters builds All plus one button per workflow in data order", () => {
  const workflows = [
    { file: "nightly-test-npu.yml", name: "Nightly Test (NPU)", label: "Nightly" },
    { file: "nightly-pr-test-npu.yml", name: "Nightly PR Test (NPU)", label: "Nightly PR Test" },
    { file: "coverage-collection-npu.yml", name: "Coverage Collection (NPU)", label: "Coverage" },
    {
      file: "release-docker-npu-nightly.yml",
      name: "Release Docker Images Nightly (NPU)",
      label: "Docker Images",
    },
  ];
  assert.deepEqual(matrixFilters(workflows), [
    { value: "all", label: "All" },
    { value: "nightly-test-npu.yml", label: "Nightly" },
    { value: "nightly-pr-test-npu.yml", label: "Nightly PR Test" },
    { value: "coverage-collection-npu.yml", label: "Coverage" },
    { value: "release-docker-npu-nightly.yml", label: "Docker Images" },
  ]);
});

test("matrixFilters falls back to the workflow name when label is absent", () => {
  const workflows = [
    { file: "nightly-test-npu.yml", name: "Nightly Test (NPU)" },
    { file: "coverage-collection-npu.yml", name: "Coverage Collection (NPU)", label: "" },
  ];
  assert.deepEqual(matrixFilters(workflows).slice(1), [
    { value: "nightly-test-npu.yml", label: "Nightly Test (NPU)" },
    { value: "coverage-collection-npu.yml", label: "Coverage Collection (NPU)" },
  ]);
});

test("matrixFilterValue falls back to all when the workflow disappears", () => {
  const workflows = [{ file: "coverage-collection-npu.yml", name: "Coverage Collection (NPU)" }];
  assert.equal(matrixFilterValue(workflows, "all"), "all");
  assert.equal(
    matrixFilterValue(workflows, "coverage-collection-npu.yml"),
    "coverage-collection-npu.yml"
  );
  assert.equal(matrixFilterValue(workflows, "nightly-test-npu.yml"), "all");
});

test("simplifyJobName handles coverage matrix jobs", () => {
  assert.deepEqual(
    simplifyJobName("coverage / extra-b-test-1-npu-a3 / extra-b-test-1-npu-a3 (1)", "coverage"),
    { main: "extra-b-test-1-npu-a3", detail: "(1)" }
  );
});

test("simplifyJobName handles coverage single-segment jobs", () => {
  assert.deepEqual(simplifyJobName("coverage / pr-gate", "coverage"), {
    main: "pr-gate",
    detail: "",
  });
});

test("simplifyJobName leaves Docker build job names alone", () => {
  assert.deepEqual(simplifyJobName("build amd64-a3"), { main: "build amd64-a3", detail: "" });
});

test("simplifyJobName splits Docker manifest jobs into name and detail", () => {
  assert.deepEqual(simplifyJobName("merge multi-arch manifest (9.2.0, 950)"), {
    main: "merge multi-arch manifest",
    detail: "(9.2.0, 950)",
  });
});

test("workflowPrefix returns coverage prefix for coverage runs", () => {
  const runs = [
    {
      jobs: [
        { name: "coverage / pr-gate" },
        { name: "coverage / extra-b-test-1-npu-a3 / extra-b-test-1-npu-a3 (1)" },
      ],
    },
  ];
  assert.equal(workflowPrefix(runs), "coverage");
});

test("workflowPrefix returns undefined for Docker image jobs", () => {
  const runs = [
    {
      jobs: [
        { name: "build amd64-a3" },
        { name: "merge multi-arch manifest (9.2.0, 950)" },
      ],
    },
  ];
  assert.equal(workflowPrefix(runs), undefined);
});

test("jobLabelHtml renders the full name in the tooltip for new job shapes", () => {
  const html = jobLabelHtml("merge multi-arch manifest (9.2.0, 950)", undefined);
  assert.match(html, /title="merge multi-arch manifest \(9\.2\.0, 950\)"/);
  assert.match(html, /<span class="job-label-main">merge multi-arch manifest<\/span>/);
  assert.match(html, /<span class="job-label-detail">\(9\.2\.0, 950\)<\/span>/);
});

test("workflowColor reads CSS variables by workflow file and falls back", () => {
  const previousDocument = globalThis.document;
  const previousGetComputedStyle = globalThis.getComputedStyle;
  const vars = {
    "--chart-wf-nightly-test": "#6f42c1",
    "--chart-wf-nightly-pr-test": "#fd7e14",
    "--chart-wf-coverage-collection": "#0d6efd",
    "--chart-wf-release-docker-nightly": "#d63384",
  };
  globalThis.document = { documentElement: {} };
  globalThis.getComputedStyle = () => ({ getPropertyValue: (name) => vars[name] || "" });
  try {
    assert.equal(workflowColor({ file: "nightly-test-npu.yml" }), "#6f42c1");
    assert.equal(workflowColor({ file: "nightly-pr-test-npu.yml" }), "#fd7e14");
    assert.equal(workflowColor({ file: "coverage-collection-npu.yml" }), "#0d6efd");
    assert.equal(workflowColor({ file: "release-docker-npu-nightly.yml" }), "#d63384");
    assert.equal(workflowColor({ file: "other.yml" }), "#6c757d");
  } finally {
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
    if (previousGetComputedStyle === undefined) delete globalThis.getComputedStyle;
    else globalThis.getComputedStyle = previousGetComputedStyle;
  }
});
