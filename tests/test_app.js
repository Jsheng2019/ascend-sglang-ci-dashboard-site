"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {
  simplifyJobName,
  workflowPrefix,
  formatSchedule,
  splitPrimaryRun,
  groupOverviewRows,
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
