import base64
import http.client
import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse

import collect


def http_error(code, headers=None):
    message = Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return HTTPError("https://api.github.com/test", code, "error", message, None)


def run_stub(run_id, branch="main", created="2026-12-01T00:00:00Z",
             started="2026-12-01T00:05:00Z", updated="2026-12-01T01:05:00Z"):
    return {
        "id": run_id,
        "run_number": run_id,
        "run_attempt": 1,
        "event": "schedule",
        "status": "completed",
        "conclusion": "success",
        "created_at": created,
        "run_started_at": started,
        "updated_at": updated,
        "head_sha": "abc123",
        "head_branch": branch,
        "html_url": f"https://github.com/sgl-project/sglang/actions/runs/{run_id}",
        "extra": "ignored",
    }


def valid_document():
    return {
        "schema_version": 1,
        "tests_rule_version": collect.TESTS_RULE_VERSION,
        "generated_at": "2026-12-22T02:00:00Z",
        "repository": "sgl-project/sglang",
        "window_days": 30,
        "workflows": [
            {
                "file": "nightly-test-npu.yml",
                "name": "Nightly Test (NPU)",
                "runs": [{"id": 1, "jobs": []}],
            },
            {
                "file": "nightly-pr-test-npu.yml",
                "name": "Nightly PR Test (NPU)",
                "runs": [{"id": 2, "jobs_error": "boom"}],
            },
        ],
    }


class DurationTests(unittest.TestCase):
    def test_duration_seconds(self):
        self.assertEqual(
            collect.duration_seconds("2026-12-18T16:05:51Z", "2026-12-18T18:10:20Z"),
            7469,
        )

    def test_missing_timestamps(self):
        self.assertIsNone(collect.duration_seconds(None, "2026-12-18T18:10:20Z"))
        self.assertIsNone(collect.duration_seconds("2026-12-18T16:05:51Z", None))
        self.assertIsNone(collect.duration_seconds("", ""))


class SummaryTests(unittest.TestCase):
    def test_counts_conclusions(self):
        jobs = [
            {"conclusion": "success"},
            {"conclusion": "success"},
            {"conclusion": "failure"},
            {"conclusion": "cancelled"},
            {"conclusion": "skipped"},
            {"conclusion": "timed_out"},
            {"conclusion": None},
        ]
        self.assertEqual(
            collect.summarize_jobs(jobs),
            {"total": 7, "success": 2, "failure": 1, "cancelled": 1, "skipped": 1},
        )

    def test_empty(self):
        self.assertEqual(
            collect.summarize_jobs([]),
            {"total": 0, "success": 0, "failure": 0, "cancelled": 0, "skipped": 0},
        )


class FilterRunsTests(unittest.TestCase):
    def test_keeps_main_branch_runs_in_window(self):
        since = datetime(2026, 12, 1, tzinfo=timezone.utc)
        runs = [
            {"id": 1, "head_branch": "main", "event": "schedule", "created_at": "2026-12-02T00:00:00Z"},
            {"id": 2, "head_branch": "feature", "event": "schedule", "created_at": "2026-12-02T00:00:00Z"},
            {"id": 3, "head_branch": "main", "event": "schedule", "created_at": "2026-11-30T00:00:00Z"},
            {"id": 4, "head_branch": "main", "event": "workflow_dispatch", "created_at": "2026-12-01T00:00:00Z"},
            {"id": 5, "event": "schedule", "created_at": "2026-12-02T00:00:00Z"},
        ]
        kept = collect.filter_runs(runs, since=since)
        self.assertEqual([run["id"] for run in kept], [1, 4])

    def test_branch_only_when_since_missing(self):
        runs = [
            {"id": 1, "head_branch": "main", "event": "schedule"},
            {"id": 2, "head_branch": "other", "event": "schedule"},
        ]
        self.assertEqual([run["id"] for run in collect.filter_runs(runs)], [1])

    def test_keeps_only_schedule_and_workflow_dispatch_events(self):
        events = ["schedule", "workflow_dispatch", "pull_request", "push", None]
        runs = [
            {"id": index, "head_branch": "main", "event": event}
            for index, event in enumerate(events)
        ]
        kept = collect.filter_runs(runs)
        self.assertEqual([run["id"] for run in kept], [0, 1])

    def test_pull_request_run_on_main_branch_is_dropped(self):
        runs = [
            {"id": 1, "head_branch": "main", "event": "pull_request"},
            {"id": 2, "head_branch": "main", "event": "schedule"},
        ]
        self.assertEqual([run["id"] for run in collect.filter_runs(runs)], [2])


class BuildTests(unittest.TestCase):
    def test_build_job_keeps_fields_and_finds_first_failed_step(self):
        raw = {
            "id": 11,
            "name": "job-a",
            "status": "completed",
            "conclusion": "failure",
            "started_at": "2026-12-18T16:05:51Z",
            "completed_at": "2026-12-18T16:25:51Z",
            "runner_name": "runner-1",
            "runner_labels": ["linux-aarch64-a3-800t-8"],
            "html_url": "https://example.com/job/11",
            "steps": [
                {"name": "Set up job", "conclusion": "success"},
                {"name": "Run tests", "conclusion": "failure"},
                {"name": "Cleanup", "conclusion": "failure"},
            ],
            "extra": "ignored",
        }
        self.assertEqual(
            collect.build_job(raw),
            {
                "id": 11,
                "name": "job-a",
                "status": "completed",
                "conclusion": "failure",
                "started_at": "2026-12-18T16:05:51Z",
                "completed_at": "2026-12-18T16:25:51Z",
                "duration_seconds": 1200,
                "runner_name": "runner-1",
                "runner_labels": ["linux-aarch64-a3-800t-8"],
                "html_url": "https://example.com/job/11",
                "failed_step": "Run tests",
            },
        )

    def test_build_job_without_failure(self):
        raw = {
            "id": 12,
            "conclusion": "success",
            "steps": [{"name": "Run tests", "conclusion": "success"}],
        }
        job = collect.build_job(raw)
        self.assertIsNone(job["failed_step"])
        self.assertEqual(job["runner_labels"], [])
        self.assertIsNone(job["duration_seconds"])

    def test_build_run_with_jobs(self):
        raw = run_stub(100)
        raw["conclusion"] = "failure"
        jobs = [
            {"id": 1, "conclusion": "success"},
            {"id": 2, "conclusion": "failure"},
        ]
        run = collect.build_run(raw, jobs)
        self.assertEqual(run["id"], 100)
        self.assertEqual(run["run_attempt"], 1)
        self.assertEqual(run["head_sha"], "abc123")
        self.assertEqual(run["duration_seconds"], 3600)
        self.assertEqual(
            run["summary"],
            {"total": 2, "success": 1, "failure": 1, "cancelled": 0, "skipped": 0},
        )
        self.assertEqual([job["id"] for job in run["jobs"]], [1, 2])
        self.assertNotIn("jobs_error", run)
        self.assertNotIn("extra", run)
        self.assertNotIn("head_branch", run)

    def test_build_run_with_jobs_error(self):
        run = collect.build_run(run_stub(101), [], jobs_error="HTTP Error 500")
        self.assertEqual(run["jobs_error"], "HTTP Error 500")
        self.assertNotIn("jobs", run)
        self.assertEqual(run["summary"]["total"], 0)


class RetryStatusTests(unittest.TestCase):
    def test_retryable_statuses(self):
        self.assertTrue(collect.is_retryable_status(429, {}))
        self.assertTrue(collect.is_retryable_status(500, {}))
        self.assertTrue(collect.is_retryable_status(599, {}))
        self.assertTrue(collect.is_retryable_status(403, {"X-RateLimit-Remaining": "0"}))
        self.assertTrue(collect.is_retryable_status(403, {"Retry-After": "10"}))

    def test_non_retryable_statuses(self):
        self.assertFalse(collect.is_retryable_status(403, {}))
        self.assertFalse(collect.is_retryable_status(404, {}))
        self.assertFalse(collect.is_retryable_status(400, {}))
        self.assertFalse(collect.is_retryable_status(302, {}))


class FetchJsonTests(unittest.TestCase):
    def test_sends_required_headers(self):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            captured["timeout"] = timeout
            return io.BytesIO(b'{"ok": true}')

        with mock.patch("collect.urllib.request.urlopen", side_effect=fake_urlopen) as urlopen:
            result = collect.fetch_json("https://api.github.com/test", "secret", sleep=lambda _: None)

        self.assertEqual(result, {"ok": True})
        urlopen.assert_called_once()
        headers = {key.lower(): value for key, value in captured["request"].header_items()}
        self.assertEqual(headers["accept"], "application/vnd.github+json")
        self.assertTrue(headers["user-agent"])
        self.assertEqual(headers["authorization"], "Bearer secret")
        self.assertEqual(captured["timeout"], collect.REQUEST_TIMEOUT)

    def test_retries_server_error_then_succeeds(self):
        sleeps = []
        side_effect = [http_error(500), io.BytesIO(b'{"ok": true}')]
        with mock.patch("collect.urllib.request.urlopen", side_effect=side_effect) as urlopen:
            result = collect.fetch_json("https://api.github.com/test", "t", sleep=sleeps.append)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(sleeps, [1])

    def test_retries_at_most_three_times(self):
        sleeps = []
        with mock.patch("collect.urllib.request.urlopen", side_effect=http_error(503)) as urlopen:
            with self.assertRaises(HTTPError):
                collect.fetch_json("https://api.github.com/test", "t", sleep=sleeps.append)
        self.assertEqual(urlopen.call_count, 4)
        self.assertEqual(sleeps, [1, 2, 4])

    def test_retries_rate_limited_403(self):
        sleeps = []
        error = http_error(403, {"X-RateLimit-Remaining": "0"})
        with mock.patch(
            "collect.urllib.request.urlopen",
            side_effect=[error, io.BytesIO(b'{"ok": true}')],
        ) as urlopen:
            result = collect.fetch_json("https://api.github.com/test", "t", sleep=sleeps.append)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(sleeps, [1])

    def test_does_not_retry_client_error(self):
        sleeps = []
        with mock.patch("collect.urllib.request.urlopen", side_effect=http_error(404)) as urlopen:
            with self.assertRaises(HTTPError):
                collect.fetch_json("https://api.github.com/test", "t", sleep=sleeps.append)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_does_not_retry_plain_403(self):
        sleeps = []
        with mock.patch("collect.urllib.request.urlopen", side_effect=http_error(403)) as urlopen:
            with self.assertRaises(HTTPError):
                collect.fetch_json("https://api.github.com/test", "t", sleep=sleeps.append)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_retries_network_error_then_succeeds(self):
        sleeps = []
        responses = [URLError("boom"), io.BytesIO(b'{"ok": true}')]
        with mock.patch("collect.urllib.request.urlopen", side_effect=responses) as urlopen:
            result = collect.fetch_json("https://api.github.com/test", "t", sleep=sleeps.append)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(sleeps, [1])

    def test_gives_up_after_three_network_errors(self):
        sleeps = []
        with mock.patch("collect.urllib.request.urlopen", side_effect=URLError("boom")) as urlopen:
            with self.assertRaises(URLError):
                collect.fetch_json("https://api.github.com/test", "t", sleep=sleeps.append)
        self.assertEqual(urlopen.call_count, 4)
        self.assertEqual(sleeps, [1, 2, 4])


class FetchJobsTests(unittest.TestCase):
    def test_paginates_over_100_jobs(self):
        first_page = {"total_count": 101, "jobs": [{"id": index} for index in range(100)]}
        second_page = {"total_count": 101, "jobs": [{"id": 100}]}
        with mock.patch("collect.fetch_json", side_effect=[first_page, second_page]) as fetch_json:
            jobs = collect.fetch_jobs(555, "tok")
        self.assertEqual(len(jobs), 101)
        self.assertEqual(fetch_json.call_count, 2)
        first_url = fetch_json.call_args_list[0].args[0]
        second_url = fetch_json.call_args_list[1].args[0]
        self.assertTrue(first_url.endswith("/actions/runs/555/jobs?per_page=100"))
        self.assertTrue(second_url.endswith("/actions/runs/555/jobs?per_page=100&page=2"))

    def test_stops_after_complete_first_page(self):
        page = {"total_count": 2, "jobs": [{"id": 1}, {"id": 2}]}
        with mock.patch("collect.fetch_json", return_value=page) as fetch_json:
            jobs = collect.fetch_jobs(556, "tok")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(fetch_json.call_count, 1)

    def test_stops_when_total_count_reached(self):
        page = {"total_count": 100, "jobs": [{"id": index} for index in range(100)]}
        with mock.patch("collect.fetch_json", return_value=page) as fetch_json:
            jobs = collect.fetch_jobs(557, "tok")
        self.assertEqual(len(jobs), 100)
        self.assertEqual(fetch_json.call_count, 1)


class FetchWorkflowRunsTests(unittest.TestCase):
    def test_builds_url_and_filters_runs(self):
        since = datetime(2026, 11, 22, 2, 0, 0, tzinfo=timezone.utc)
        payload = {
            "workflow_runs": [
                {"id": 1, "head_branch": "main", "event": "schedule", "created_at": "2026-12-01T00:00:00Z"},
                {"id": 2, "head_branch": "feature", "event": "schedule", "created_at": "2026-12-01T00:00:00Z"},
                {"id": 3, "head_branch": "main", "event": "schedule", "created_at": "2026-11-01T00:00:00Z"},
            ]
        }
        with mock.patch("collect.fetch_json", return_value=payload) as fetch_json:
            runs = collect.fetch_workflow_runs("nightly-test-npu.yml", since, "tok")
        self.assertEqual([run["id"] for run in runs], [1])
        url = fetch_json.call_args.args[0]
        parsed = urlparse(url)
        self.assertEqual(
            parsed.path,
            "/repos/sgl-project/sglang/actions/workflows/nightly-test-npu.yml/runs",
        )
        self.assertEqual(
            parse_qs(parsed.query),
            {
                "branch": ["main"],
                "per_page": ["100"],
                "created": [">=2026-11-22T02:00:00Z"],
            },
        )
        self.assertEqual(fetch_json.call_args.args[1], "tok")


    def test_paginates_when_a_page_is_full(self):
        since = datetime(2026, 11, 22, tzinfo=timezone.utc)
        run = {"head_branch": "main", "event": "schedule", "created_at": "2026-12-01T00:00:00Z"}
        first_page = {"workflow_runs": [dict(run, id=i) for i in range(100)]}
        second_page = {"workflow_runs": [dict(run, id=100)]}
        with mock.patch("collect.fetch_json", side_effect=[first_page, second_page]) as fetch_json:
            runs = collect.fetch_workflow_runs("nightly-test-npu.yml", since, "tok")
        self.assertEqual(len(runs), 101)
        self.assertEqual(fetch_json.call_count, 2)
        self.assertIn("page=2", fetch_json.call_args_list[1].args[0])


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 2, 0, 0, tzinfo=timezone.utc)

    def test_collect_builds_document_and_records_job_errors(self):
        raw_runs = {
            "nightly-test-npu.yml": [
                run_stub(2, started="2026-12-18T16:05:51Z", updated="2026-12-18T17:05:51Z"),
                run_stub(1, started="2026-12-17T16:05:51Z", updated="2026-12-17T17:05:51Z"),
            ],
            "nightly-pr-test-npu.yml": [
                run_stub(3, started="2026-12-18T08:05:51Z", updated="2026-12-18T08:15:51Z"),
            ],
            "coverage-collection-npu.yml": [],
            "release-docker-npu-nightly.yml": [],
        }
        calls = []

        def fake_fetch_runs(workflow_file, since, token):
            calls.append((workflow_file, since, token))
            return raw_runs[workflow_file]

        def fake_fetch_jobs(run_id, token):
            if run_id == 2:
                raise http_error(500)
            if run_id == 1:
                return [
                    {"id": 11, "conclusion": "success"},
                    {"id": 12, "conclusion": "failure"},
                ]
            return [{"id": 13, "conclusion": "skipped"}]

        with mock.patch("collect.fetch_workflow_runs", side_effect=fake_fetch_runs), \
                mock.patch("collect.fetch_jobs", side_effect=fake_fetch_jobs), \
                mock.patch("collect.fetch_schedule", return_value=["0 16 * * *"]):
            document = collect.collect(30, "tok", now=self.now)

        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["generated_at"], "2026-12-22T02:00:00Z")
        self.assertEqual(document["repository"], "sgl-project/sglang")
        self.assertEqual(document["window_days"], 30)
        self.assertEqual(
            [workflow["file"] for workflow in document["workflows"]],
            [
                "nightly-test-npu.yml",
                "nightly-pr-test-npu.yml",
                "coverage-collection-npu.yml",
                "release-docker-npu-nightly.yml",
            ],
        )
        self.assertEqual(
            [workflow["name"] for workflow in document["workflows"]],
            [
                "Nightly Test (NPU)",
                "Nightly PR Test (NPU)",
                "Coverage Collection (NPU)",
                "Release Docker Images Nightly (NPU)",
            ],
        )
        self.assertEqual(
            [workflow["label"] for workflow in document["workflows"]],
            ["Nightly", "Nightly PR Test", "Coverage", "Docker Images"],
        )
        self.assertEqual(calls[0][1], self.now - timedelta(days=30))
        self.assertTrue(all(call[2] == "tok" for call in calls))

        first = document["workflows"][0]["runs"]
        self.assertEqual([run["id"] for run in first], [1, 2])
        self.assertEqual(
            first[0]["summary"],
            {"total": 2, "success": 1, "failure": 1, "cancelled": 0, "skipped": 0},
        )
        self.assertEqual(len(first[0]["jobs"]), 2)
        # Jobs without a "Run test" step get 0/0 and need no log archive.
        self.assertEqual(first[0]["jobs"][0]["tests_passed"], 0)
        self.assertEqual(first[0]["jobs"][0]["tests_total"], 0)
        self.assertNotIn("tests_error", first[0])
        self.assertNotIn("jobs", first[1])
        self.assertIn("500", first[1]["jobs_error"])
        self.assertEqual(first[1]["summary"]["total"], 0)

        second = document["workflows"][1]["runs"]
        self.assertEqual([run["id"] for run in second], [3])
        self.assertEqual(second[0]["summary"]["skipped"], 1)
        self.assertEqual(second[0]["jobs"][0]["tests_total"], 0)

    def test_collect_fails_when_run_list_fails(self):
        with mock.patch("collect.fetch_workflow_runs", side_effect=http_error(500)), \
                mock.patch("collect.fetch_schedule", return_value=["0 16 * * *"]):
            with self.assertRaises(HTTPError):
                collect.collect(30, "tok", now=self.now)

    def test_collect_records_schedule_and_schedule_error(self):
        content = base64.b64encode(
            b'on:\n  schedule:\n    - cron: "0 8 * * *"\n    - cron: "0 20 * * *"\n'
        ).decode()

        def fake_fetch_json(url, token, sleep=None):
            if "nightly-test-npu.yml" in url:
                return {"content": content}
            raise http_error(404)

        with mock.patch("collect.fetch_workflow_runs", return_value=[]), \
                mock.patch("collect.fetch_json", side_effect=fake_fetch_json):
            document = collect.collect(30, "tok", now=self.now)

        first = document["workflows"][0]
        second = document["workflows"][1]
        self.assertEqual(first["schedule"], ["0 8 * * *", "0 20 * * *"])
        self.assertNotIn("schedule_error", first)
        self.assertNotIn("schedule", second)
        self.assertTrue(second["schedule_error"])
        self.assertEqual(
            list(first)[:3],
            ["file", "name", "schedule"],
        )


class ParseCronsTests(unittest.TestCase):
    def test_single_quoted_cron(self):
        text = 'on:\n  schedule:\n    - cron: "0 16 * * *"\n'
        self.assertEqual(collect.parse_crons(text), ["0 16 * * *"])

    def test_two_crons_on_separate_lines(self):
        text = "on:\n  schedule:\n    - cron: '0 8,20 * * *'\n    - cron: 0 16 * * *\n"
        self.assertEqual(collect.parse_crons(text), ["0 8,20 * * *", "0 16 * * *"])

    def test_no_crons(self):
        text = "on:\n  push:\n    branches: [main]\n"
        self.assertEqual(collect.parse_crons(text), [])


class FetchScheduleTests(unittest.TestCase):
    def test_decodes_content_and_parses_crons(self):
        content = base64.b64encode(b'    - cron: "0 16 * * *"\n').decode()
        with mock.patch("collect.fetch_json", return_value={"content": content}) as fetch_json:
            schedule = collect.fetch_schedule("nightly-test-npu.yml", "tok")
        self.assertEqual(schedule, ["0 16 * * *"])
        self.assertEqual(
            fetch_json.call_args.args[0],
            "https://api.github.com/repos/sgl-project/sglang/contents/.github/workflows/nightly-test-npu.yml",
        )
        self.assertEqual(fetch_json.call_args.args[1], "tok")

    def test_returns_none_on_failure(self):
        with mock.patch("collect.fetch_json", side_effect=http_error(404)):
            self.assertIsNone(collect.fetch_schedule("nightly-test-npu.yml", "tok"))
        with mock.patch("collect.fetch_json", return_value={"content": None}):
            self.assertIsNone(collect.fetch_schedule("nightly-test-npu.yml", "tok"))


class ValidateDataTests(unittest.TestCase):
    def test_valid_document(self):
        self.assertEqual(collect.validate_data(valid_document()), [])

    def test_accepts_schedule_or_schedule_error(self):
        data = valid_document()
        data["workflows"][0]["schedule"] = ["0 16 * * *"]
        data["workflows"][1]["schedule_error"] = "could not read workflow file"
        self.assertEqual(collect.validate_data(data), [])

    def test_rejects_invalid_schedule(self):
        for schedule in ("0 16 * * *", [1], None, {"cron": "0 16 * * *"}):
            with self.subTest(schedule=schedule):
                data = valid_document()
                data["workflows"][0]["schedule"] = schedule
                self.assertTrue(collect.validate_data(data))

    def test_rejects_invalid_schedule_error(self):
        for schedule_error in ("", None, 5, []):
            with self.subTest(schedule_error=schedule_error):
                data = valid_document()
                data["workflows"][0]["schedule_error"] = schedule_error
                self.assertTrue(collect.validate_data(data))

    def test_rejects_wrong_schema_version(self):
        for version in (0, 2, "1", None, True):
            with self.subTest(version=version):
                data = valid_document()
                data["schema_version"] = version
                self.assertTrue(collect.validate_data(data))

    def test_rejects_empty_runs(self):
        data = valid_document()
        data["workflows"][0]["runs"] = []
        errors = collect.validate_data(data)
        self.assertTrue(errors)
        self.assertIn("nightly-test-npu.yml", errors[0])

    def test_rejects_run_without_jobs_or_jobs_error(self):
        data = valid_document()
        data["workflows"][0]["runs"][0] = {"id": 7}
        errors = collect.validate_data(data)
        self.assertTrue(errors)
        self.assertIn("7", errors[0])

    def test_rejects_missing_or_empty_workflows(self):
        for workflows in (None, [], {}):
            with self.subTest(workflows=workflows):
                data = valid_document()
                data["workflows"] = workflows
                self.assertTrue(collect.validate_data(data))

    def test_rejects_non_object_data(self):
        self.assertTrue(collect.validate_data([]))

    def test_accepts_valid_test_fields(self):
        for passed, total in ((None, None), (0, 0), (3, 5)):
            with self.subTest(passed=passed, total=total):
                data = valid_document()
                data["workflows"][0]["runs"][0]["jobs"] = [
                    {"id": 1, "tests_passed": passed, "tests_total": total}
                ]
                data["workflows"][0]["runs"][0]["tests_error"] = "HTTP Error 404"
                data["workflows"][0]["label"] = "Nightly"
                self.assertEqual(collect.validate_data(data), [])

    def test_accepts_jobs_without_test_fields(self):
        data = valid_document()
        data["workflows"][0]["runs"][0]["jobs"] = [{"id": 1}]
        self.assertEqual(collect.validate_data(data), [])

    def test_rejects_invalid_test_counts(self):
        cases = [
            {"tests_passed": 1},
            {"tests_total": 1},
            {"tests_passed": None, "tests_total": 0},
            {"tests_passed": 0, "tests_total": None},
            {"tests_passed": True, "tests_total": 1},
            {"tests_passed": 0, "tests_total": True},
            {"tests_passed": -1, "tests_total": 1},
            {"tests_passed": 0, "tests_total": -1},
            {"tests_passed": 6, "tests_total": 5},
            {"tests_passed": "3", "tests_total": 5},
            {"tests_passed": 3.0, "tests_total": 5},
        ]
        for job in cases:
            with self.subTest(job=job):
                data = valid_document()
                data["workflows"][0]["runs"][0]["jobs"] = [dict({"id": 1}, **job)]
                self.assertTrue(collect.validate_data(data))

    def test_rejects_invalid_tests_error(self):
        for value in ("", None, 5, []):
            with self.subTest(value=value):
                data = valid_document()
                data["workflows"][0]["runs"][0]["tests_error"] = value
                self.assertTrue(collect.validate_data(data))

    def test_rejects_invalid_label(self):
        for value in ("", None, 5, []):
            with self.subTest(value=value):
                data = valid_document()
                data["workflows"][0]["label"] = value
                self.assertTrue(collect.validate_data(data))


class CheckModeTests(unittest.TestCase):
    def test_check_accepts_valid_file_without_token(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nightly-ci.json"
            path.write_text(json.dumps(valid_document()), encoding="utf-8")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {"GH_TOKEN": ""}):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = collect.main(["--check", str(path)])
            self.assertEqual(code, 0)
            self.assertIn("ok", stdout.getvalue())
            self.assertEqual(stderr.getvalue(), "")

    def test_check_rejects_invalid_data(self):
        data = valid_document()
        data["schema_version"] = 2
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nightly-ci.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            stderr = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = collect.main(["--check", str(path)])
            self.assertNotEqual(code, 0)
            self.assertIn("schema_version", stderr.getvalue())

    def test_check_rejects_missing_file_and_invalid_json(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.json"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertNotEqual(collect.main(["--check", str(missing)]), 0)
            bad = Path(directory) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertNotEqual(collect.main(["--check", str(bad)]), 0)


class MainTests(unittest.TestCase):
    def test_missing_token_exits_nonzero(self):
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"GH_TOKEN": ""}), redirect_stderr(stderr):
            code = collect.main([])
        self.assertNotEqual(code, 0)
        self.assertIn("GH_TOKEN", stderr.getvalue())

    def test_rejects_non_positive_days(self):
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), redirect_stderr(stderr):
            code = collect.main(["--days", "0"])
        self.assertNotEqual(code, 0)
        self.assertIn("--days", stderr.getvalue())

    def test_writes_output_file(self):
        document = valid_document()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nested" / "nightly-ci.json"
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                    mock.patch("collect.load_previous", return_value={}) as load_previous, \
                    mock.patch("collect.collect", return_value=document) as mock_collect, \
                    redirect_stdout(io.StringIO()):
                code = collect.main(["--days", "7", "--output", str(output)])
            self.assertEqual(code, 0)
            self.assertEqual(mock_collect.call_args.args, (7, "tok"))
            self.assertEqual(mock_collect.call_args.kwargs["cache"], {})
            self.assertTrue(mock_collect.call_args.kwargs["read_logs"])
            self.assertIsInstance(mock_collect.call_args.kwargs["stats"], dict)
            load_previous.assert_called_once_with(collect.PREVIOUS_DATA_URL)
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), document)

    def test_collection_failure_does_not_write_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nightly-ci.json"
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                    mock.patch("collect.load_previous", return_value={}), \
                    mock.patch("collect.collect", side_effect=http_error(500)), \
                    redirect_stderr(stderr):
                code = collect.main(["--output", str(output)])
            self.assertNotEqual(code, 0)
            self.assertFalse(output.exists())
            self.assertIn("collection failed", stderr.getvalue())

    def test_previous_option_loads_cache(self):
        document = valid_document()
        previous = valid_document()
        previous["workflows"][0]["runs"][0]["jobs"] = [
            {"id": 11, "tests_passed": 3, "tests_total": 5},
            {"id": 12, "tests_passed": None, "tests_total": None},
            {"id": 13},
        ]
        with tempfile.TemporaryDirectory() as directory:
            previous_path = Path(directory) / "prev.json"
            previous_path.write_text(json.dumps(previous), encoding="utf-8")
            output = Path(directory) / "out.json"
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                    mock.patch("collect.collect", return_value=document) as mock_collect, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = collect.main(
                    ["--previous", str(previous_path), "--output", str(output)]
                )
        self.assertEqual(code, 0)
        self.assertEqual(
            mock_collect.call_args.kwargs["cache"],
            {"11": (3, 5), "12": (None, None)},
        )

    def test_no_previous_option_starts_with_empty_cache(self):
        document = valid_document()
        previous = valid_document()
        previous["workflows"][0]["runs"][0]["jobs"] = [
            {"id": 11, "tests_passed": 3, "tests_total": 5},
        ]
        with tempfile.TemporaryDirectory() as directory:
            previous_path = Path(directory) / "prev.json"
            previous_path.write_text(json.dumps(previous), encoding="utf-8")
            output = Path(directory) / "out.json"
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                    mock.patch("collect.collect", return_value=document) as mock_collect, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = collect.main(
                    ["--previous", str(previous_path), "--no-previous", "--output", str(output)]
                )
        self.assertEqual(code, 0)
        self.assertEqual(mock_collect.call_args.kwargs["cache"], {})

    def test_skip_logs_option_turns_off_log_reading(self):
        document = valid_document()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out.json"
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                    mock.patch("collect.load_previous") as load_previous, \
                    mock.patch("collect.collect", return_value=document) as mock_collect, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = collect.main(["--skip-logs", "--output", str(output)])
        self.assertEqual(code, 0)
        self.assertFalse(mock_collect.call_args.kwargs["read_logs"])
        self.assertEqual(mock_collect.call_args.kwargs["cache"], {})
        load_previous.assert_not_called()

    def test_unreadable_previous_prints_warning_and_continues(self):
        document = valid_document()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out.json"
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                    mock.patch("collect.collect", return_value=document) as mock_collect, \
                    redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code = collect.main(
                    ["--previous", str(Path(directory) / "missing.json"), "--output", str(output)]
                )
        self.assertEqual(code, 0)
        self.assertEqual(mock_collect.call_args.kwargs["cache"], {})
        warning_lines = [line for line in stderr.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(warning_lines), 1)
        self.assertIn("warning", warning_lines[0].lower())

    def test_prints_collection_stats_line(self):
        document = valid_document()

        def fake_collect(days, token, **kwargs):
            kwargs["stats"].update(
                {"runs": 9, "archives_read": 4, "cached_runs": 3, "tests_error_runs": 1}
            )
            return document

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out.json"
            stdout = io.StringIO()
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                    mock.patch("collect.load_previous", return_value={}), \
                    mock.patch("collect.collect", side_effect=fake_collect), \
                    redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                code = collect.main(["--output", str(output)])
        self.assertEqual(code, 0)
        lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
        stats_line = lines[-1]
        for number in ("9", "4", "3", "1"):
            self.assertIn(number, stats_line)


def make_zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def raw_job(job_id, name, has_test=True, started_at="2026-12-18T16:00:00Z"):
    steps = [{"name": "Set up job", "conclusion": "success"}]
    if has_test:
        steps.append({"name": "Run test", "conclusion": "success"})
    return {
        "id": job_id,
        "name": name,
        "status": "completed",
        "conclusion": "success",
        "started_at": started_at,
        "completed_at": started_at,
        "steps": steps,
    }


class ParseSummaryLineTests(unittest.TestCase):
    def test_passed_total_format(self):
        line = "2026-12-21T20:32:06.1409529Z Test Summary: 29/29 passed\n"
        self.assertEqual(collect.parse_summary_line(line), (29, 29))

    def test_counts_format(self):
        line = "2026-12-21T20:32:06.1409529Z Test Summary: total 11, passed 11, failed 0\n"
        self.assertEqual(collect.parse_summary_line(line), (11, 11))

    def test_counts_format_with_failures(self):
        line = "2026-12-21T20:32:06Z Test Summary: total 11, passed 9, failed 2\n"
        self.assertEqual(collect.parse_summary_line(line), (9, 11))

    def test_ansi_escapes_and_bom(self):
        line = "\ufeff\x1b[32;1m2026-12-21T20:32:06.1409529Z \x1b[0mTest Summary: 3/5 passed\x1b[0m\n"
        self.assertEqual(collect.parse_summary_line(line), (3, 5))

    def test_without_timestamp_or_with_extra_spaces(self):
        self.assertEqual(collect.parse_summary_line("Test Summary: 2/2 passed"), (2, 2))
        self.assertEqual(
            collect.parse_summary_line("2026-12-21T20:32:06Z    Test Summary: total 4, passed 3, failed 1"),
            (3, 4),
        )

    def test_lines_that_merely_contain_the_words_do_not_count(self):
        lines = [
            "2026-12-21T20:32:06Z some log Test Summary: 3/3 passed",
            "2026-12-21T20:32:06Z echo Test Summary: 1/1 passed",
            "2026-12-21T20:32:06Z ##[group]Test Summary: 3/3 passed",
            "2026-12-21T20:32:06Z Test Summary: 3/3 failed",
            "2026-12-21T20:32:06Z Test Summary: total 4, passed 3",
            "2026-12-21T20:32:06Z Test Summary: 5/3 passed",
            "2026-12-21T20:32:06Z Test Summary: total 2, passed 3, failed 0",
            "2026-12-21T20:32:06Z Test Summary:",
        ]
        for line in lines:
            with self.subTest(line=line):
                self.assertIsNone(collect.parse_summary_line(line))


class ReadLogArchiveTests(unittest.TestCase):
    def test_streams_entries_and_sums_summaries(self):
        archive = make_zip(
            {
                "1_job-a (0).txt": (
                    b"\xef\xbb\xbf\x1b[32;1m2026-12-21T20:32:06.1409529Z Test Summary: 29/29 passed\x1b[0m\n"
                    b"2026-12-21T20:33:06.1409529Z some output Test Summary: 9/9 passed\n"
                    b"2026-12-21T20:34:06.1409529Z Test Summary: total 11, passed 10, failed 1\n"
                ),
                "2_job-b (0).txt": b"2026-12-21T20:35:06.1409529Z no summary at all\n",
                "3_job-c/system.txt": b"2026-12-21T20:36:06.1409529Z Test Summary: 5/5 passed\n",
            }
        )
        entries = collect.read_log_archive(archive)
        self.assertEqual([entry["name"] for entry in entries], ["1_job-a (0).txt", "2_job-b (0).txt"])
        first, second = entries
        self.assertEqual((first["passed"], first["total"]), (39, 40))
        self.assertTrue(first["has_summary"])
        self.assertEqual(first["first_time"], datetime(2026, 12, 21, 20, 32, 6, 140952, tzinfo=timezone.utc))
        self.assertIsNone(second["passed"])
        self.assertIsNone(second["total"])
        self.assertFalse(second["has_summary"])
        self.assertEqual(second["first_time"], datetime(2026, 12, 21, 20, 35, 6, 140952, tzinfo=timezone.utc))

    def test_rejects_archive_that_unpacks_too_large(self):
        archive = make_zip({"1_job-a (0).txt": b"x" * 1000})
        with mock.patch.object(collect, "MAX_UNPACKED_BYTES", 100):
            with self.assertRaises(ValueError):
                collect.read_log_archive(archive)

    def test_rejects_invalid_zip(self):
        with self.assertRaises(zipfile.BadZipFile):
            collect.read_log_archive(b"not a zip")


class DownloadArchiveTests(unittest.TestCase):
    def test_does_not_send_authorization_header(self):
        payload = b"PK fake archive bytes"
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            return io.BytesIO(payload)

        with mock.patch("collect.urllib.request.urlopen", side_effect=fake_urlopen):
            data = collect.download_archive("https://example.com/archive.zip", sleep=lambda _: None)
        self.assertEqual(data, payload)
        headers = {key.lower(): value for key, value in captured["request"].header_items()}
        self.assertNotIn("authorization", headers)

    def test_rejects_archive_that_is_too_large(self):
        with mock.patch.object(collect, "MAX_ARCHIVE_BYTES", 4), \
                mock.patch("collect.urllib.request.urlopen", return_value=io.BytesIO(b"x" * 100)) as urlopen:
            with self.assertRaises(ValueError):
                collect.download_archive("https://example.com/archive.zip", sleep=lambda _: None)
        self.assertEqual(urlopen.call_count, 1)


class LogsLocationTests(unittest.TestCase):
    def test_uses_no_redirect_opener_and_returns_location(self):
        captured = {}

        class FakeOpener:
            def open(self, request, timeout=None):
                captured["request"] = request
                raise http_error(302, {"Location": "https://example.com/archive.zip"})

        with mock.patch("collect.urllib.request.build_opener", return_value=FakeOpener()) as build_opener:
            location = collect.request_logs_location(42, "secret", sleep=lambda _: None)
        self.assertEqual(location, "https://example.com/archive.zip")
        build_opener.assert_called_once_with(collect.NoRedirectHandler)
        headers = {key.lower(): value for key, value in captured["request"].header_items()}
        self.assertEqual(headers["authorization"], "Bearer secret")
        self.assertIn("/actions/runs/42/logs", captured["request"].full_url)

    def test_retries_on_server_error(self):
        calls = []

        class FakeOpener:
            def open(self, request, timeout=None):
                calls.append(request)
                if len(calls) == 1:
                    raise http_error(500)
                raise http_error(302, {"Location": "https://example.com/a.zip"})

        sleeps = []
        with mock.patch("collect.urllib.request.build_opener", return_value=FakeOpener()):
            location = collect.request_logs_location(42, "secret", sleep=sleeps.append)
        self.assertEqual(location, "https://example.com/a.zip")
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [1])

    def test_no_redirect_handler_refuses_redirect(self):
        handler = collect.NoRedirectHandler()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://example.com"))


class MatchLogEntriesTests(unittest.TestCase):
    def entry(self, name, passed=1, total=1, has_summary=True, first_time=None):
        return {
            "name": name,
            "passed": passed if has_summary else None,
            "total": total if has_summary else None,
            "has_summary": has_summary,
            "first_time": first_time,
        }

    def test_first_pass_matches_last_segment(self):
        entries = [
            self.entry("12_pr-test-npu _ extra-b-test-4-npu-a3 _ extra-b-test-4-npu-a3 (0).txt"),
            self.entry("33_nightly-test-8-npu-a3 _ nightly-test-8-npu-a3 (0).txt"),
        ]
        jobs = [
            {
                "name": "pr-test-npu / extra-b-test-4-npu-a3 / extra-b-test-4-npu-a3 (0)",
                "started_at": "2026-12-18T16:00:00Z",
            },
            {
                "name": "nightly-test-8-npu-a3 / nightly-test-8-npu-a3 (0)",
                "started_at": "2026-12-18T16:00:00Z",
            },
        ]
        matched = collect.match_log_entries(entries, jobs)
        self.assertEqual(matched[0]["name"], entries[0]["name"])
        self.assertEqual(matched[1]["name"], entries[1]["name"])

    def test_first_pass_requires_unique_segment(self):
        entries = [
            self.entry("1_dup.txt", has_summary=False),
            self.entry("2_dup.txt", has_summary=False),
        ]
        jobs = [{"name": "caller / dup", "started_at": "2026-12-18T16:00:00Z"}]
        matched = collect.match_log_entries(entries, jobs)
        self.assertEqual(matched, {})

    def test_second_pass_matches_prefix(self):
        entries = [self.entry("7_extra-a-test-npu.txt")]
        jobs = [{"name": "extra-a-test-npu-cov", "started_at": "2026-12-18T16:00:00Z"}]
        matched = collect.match_log_entries(entries, jobs)
        self.assertEqual(matched[0]["name"], "7_extra-a-test-npu.txt")

    def test_second_pass_requires_unique_pairing_on_both_sides(self):
        entries = [
            self.entry("1_extra-a-test.txt", has_summary=False),
            self.entry("2_extra-a-test-npu.txt", has_summary=False),
        ]
        jobs = [{"name": "extra-a-test-npu-cov", "started_at": "2026-12-18T16:00:00Z"}]
        matched = collect.match_log_entries(entries, jobs)
        self.assertEqual(matched, {})

    def test_second_pass_requires_unique_job(self):
        entries = [self.entry("1_extra-a-test-npu.txt", has_summary=False)]
        jobs = [
            {"name": "extra-a-test-npu-cov", "started_at": "2026-12-18T16:00:00Z"},
            {"name": "extra-a-test-npu-a3", "started_at": "2026-12-18T16:00:00Z"},
        ]
        matched = collect.match_log_entries(entries, jobs)
        self.assertEqual(matched, {})

    def test_third_pass_pairs_remaining_by_time_order(self):
        t1 = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
        entries = [
            self.entry("1_zeta.txt", passed=1, total=2, first_time=t2),
            self.entry("2_alpha.txt", passed=3, total=4, first_time=t1),
            self.entry("3_nosummary.txt", has_summary=False, first_time=t1),
        ]
        jobs = [
            {"name": "beta / first", "started_at": "2026-12-18T09:30:00Z"},
            {"name": "gamma / second", "started_at": "2026-12-18T10:30:00Z"},
            {"name": "delta / third", "started_at": "2026-12-18T11:30:00Z"},
        ]
        matched = collect.match_log_entries(entries, jobs)
        self.assertEqual(matched[0]["name"], "2_alpha.txt")
        self.assertEqual(matched[1]["name"], "1_zeta.txt")
        self.assertNotIn(2, matched)


class TestCountCollectionTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 22, 2, 0, 0, tzinfo=timezone.utc)

    def run_collect(self, raw_runs, jobs_by_run, log_entries=None, cache=None,
                    read_logs=True, log_error=None):
        def fake_fetch_runs(workflow_file, since, token):
            if workflow_file == "nightly-test-npu.yml":
                return raw_runs
            return []

        def fake_fetch_jobs(run_id, token):
            return jobs_by_run[run_id]

        stats = {}
        if log_error is not None:
            logs = mock.Mock(side_effect=log_error)
        else:
            logs = mock.Mock(return_value=log_entries if log_entries is not None else [])
        with mock.patch("collect.fetch_workflow_runs", side_effect=fake_fetch_runs), \
                mock.patch("collect.fetch_jobs", side_effect=fake_fetch_jobs), \
                mock.patch("collect.fetch_schedule", return_value=[]), \
                mock.patch("collect.fetch_log_entries", logs):
            document = collect.collect(
                30, "tok", now=self.now, cache=cache, read_logs=read_logs, stats=stats
            )
        return document, stats, logs

    def first_run(self, document):
        return document["workflows"][0]["runs"][0]

    def test_run_without_test_steps_gets_zero_counts_and_no_download(self):
        jobs = [raw_job(11, "build-a", has_test=False), raw_job(12, "build-b", has_test=False)]
        cache = {}
        document, stats, logs = self.run_collect([run_stub(1)], {1: jobs}, cache=cache)
        run = self.first_run(document)
        self.assertEqual(
            [(job["tests_passed"], job["tests_total"]) for job in run["jobs"]],
            [(0, 0), (0, 0)],
        )
        self.assertNotIn("tests_error", run)
        logs.assert_not_called()
        self.assertEqual(cache, {"11": (0, 0), "12": (0, 0)})
        self.assertEqual(stats["archives_read"], 0)
        self.assertEqual(stats["cached_runs"], 0)

    def test_run_with_all_jobs_cached_uses_cache_without_download(self):
        jobs = [raw_job(11, "a"), raw_job(12, "b", has_test=False)]
        cache = {"11": (7, 9), "12": (0, 0)}
        document, stats, logs = self.run_collect([run_stub(1)], {1: jobs}, cache=cache)
        run = self.first_run(document)
        self.assertEqual(run["jobs"][0]["tests_passed"], 7)
        self.assertEqual(run["jobs"][0]["tests_total"], 9)
        self.assertEqual(run["jobs"][1]["tests_total"], 0)
        logs.assert_not_called()
        self.assertEqual(stats["cached_runs"], 1)
        self.assertEqual(stats["archives_read"], 0)

    def test_null_cached_counts_are_reused(self):
        jobs = [raw_job(11, "a"), raw_job(12, "b", has_test=False)]
        cache = {"11": (None, None), "12": (0, 0)}
        document, stats, logs = self.run_collect([run_stub(1)], {1: jobs}, cache=cache)
        run = self.first_run(document)
        self.assertIsNone(run["jobs"][0]["tests_passed"])
        self.assertIsNone(run["jobs"][0]["tests_total"])
        self.assertIn("tests_total", run["jobs"][0])
        logs.assert_not_called()
        self.assertEqual(stats["cached_runs"], 1)

    def test_reads_archive_and_applies_counts(self):
        jobs = [
            raw_job(
                11,
                "pr-test-npu / extra-b-test-4-npu-a3 / extra-b-test-4-npu-a3 (0)",
                started_at="2026-12-18T16:00:00Z",
            ),
            raw_job(
                12,
                "nightly-test-8-npu-a3 / nightly-test-8-npu-a3 (0)",
                started_at="2026-12-18T16:01:00Z",
            ),
            raw_job(13, "unmatched-job", started_at="2026-12-18T16:02:00Z"),
            raw_job(14, "set-image-config", has_test=False),
        ]
        archive = make_zip(
            {
                "12_pr-test-npu _ extra-b-test-4-npu-a3 _ extra-b-test-4-npu-a3 (0).txt": (
                    b"2026-12-21T20:32:06.1409529Z Test Summary: 29/29 passed\n"
                    b"2026-12-21T20:33:06.1409529Z Test Summary: total 11, passed 10, failed 1\n"
                ),
                "33_nightly-test-8-npu-a3 _ nightly-test-8-npu-a3 (0).txt": (
                    b"2026-12-21T20:32:06.1409529Z no summary here\n"
                ),
            }
        )
        entries = collect.read_log_archive(archive)
        cache = {}
        document, stats, logs = self.run_collect(
            [run_stub(1)], {1: jobs}, log_entries=entries, cache=cache
        )
        run = self.first_run(document)
        counts = [(job["tests_passed"], job["tests_total"]) for job in run["jobs"]]
        self.assertEqual(counts, [(39, 40), (None, None), (None, None), (0, 0)])
        self.assertNotIn("tests_error", run)
        self.assertEqual(
            cache,
            {"11": (39, 40), "12": (None, None), "13": (None, None), "14": (0, 0)},
        )
        self.assertEqual(stats["archives_read"], 1)
        self.assertEqual(stats["cached_runs"], 0)
        logs.assert_called_once_with(1, "tok")

    def test_log_summary_counts_even_without_a_testing_step(self):
        jobs = [
            raw_job(11, "pr-test-npu / extra-a-test-npu", has_test=False),
            raw_job(12, "pr-test-npu / extra-b-test-4-npu-a3 / extra-b-test-4-npu-a3 (0)"),
        ]
        archive = make_zip(
            {
                "23_pr-test-npu _ extra-a-test-npu.txt": b"2026-12-22T20:10:00.0000000Z Test Summary: 100/100 passed\n",
                "12_pr-test-npu _ extra-b-test-4-npu-a3 _ extra-b-test-4-npu-a3 (0).txt": (
                    b"2026-12-22T20:20:00.0000000Z Test Summary: 1/1 passed\n"
                ),
            }
        )
        document, stats, logs = self.run_collect(
            [run_stub(1)], {1: jobs}, log_entries=collect.read_log_archive(archive), cache={}
        )
        run = self.first_run(document)
        self.assertEqual(
            [(job["tests_passed"], job["tests_total"]) for job in run["jobs"]],
            [(100, 100), (1, 1)],
        )

    def test_testing_step_names(self):
        for name in ("Run test", "Run extra tests", "Run NPU unit tests", "Run test with coverage"):
            self.assertTrue(collect.job_has_test_step({"steps": [{"name": name}]}), name)
        for name in (
            "Skip tests",
            "Upload test logs for failure analysis",
            "Set image config",
            "Generate results table",
        ):
            self.assertFalse(collect.job_has_test_step({"steps": [{"name": name}]}), name)

    def test_leftover_summaries_go_to_testing_jobs_first(self):
        jobs = [
            raw_job(11, "alpha", started_at="2026-12-18T16:00:00Z"),
            raw_job(12, "beta", has_test=False, started_at="2026-12-18T16:00:10Z"),
        ]
        archive = make_zip({"3_gamma.txt": b"2026-12-18T16:00:30Z Test Summary: 5/5 passed\n"})
        document, stats, logs = self.run_collect(
            [run_stub(1)], {1: jobs}, log_entries=collect.read_log_archive(archive), cache={}
        )
        run = self.first_run(document)
        self.assertEqual(
            [(job["tests_passed"], job["tests_total"]) for job in run["jobs"]],
            [(5, 5), (0, 0)],
        )

    def test_failed_archive_download_sets_tests_error_and_continues(self):
        jobs_by_run = {
            1: [raw_job(11, "job-a")],
            2: [raw_job(21, "job-b", has_test=False)],
        }
        document, stats, logs = self.run_collect(
            [run_stub(1), run_stub(2)], jobs_by_run, log_error=http_error(404)
        )
        runs = document["workflows"][0]["runs"]
        self.assertEqual([run["id"] for run in runs], [1, 2])
        failed = runs[0]
        self.assertIn("404", failed["tests_error"])
        for job in failed["jobs"]:
            self.assertNotIn("tests_passed", job)
            self.assertNotIn("tests_total", job)
        self.assertEqual(runs[1]["jobs"][0]["tests_total"], 0)
        self.assertEqual(stats["tests_error_runs"], 1)
        self.assertEqual(stats["archives_read"], 0)
        self.assertEqual(logs.call_count, 1)

    def test_in_progress_run_has_no_test_fields(self):
        raw = run_stub(1)
        raw["status"] = "in_progress"
        document, stats, logs = self.run_collect([raw], {1: [raw_job(11, "job-a")]})
        run = self.first_run(document)
        self.assertNotIn("tests_passed", run["jobs"][0])
        self.assertNotIn("tests_total", run["jobs"][0])
        logs.assert_not_called()

    def test_read_logs_false_writes_no_test_fields(self):
        jobs = [raw_job(11, "job-a"), raw_job(12, "job-b", has_test=False)]
        document, stats, logs = self.run_collect(
            [run_stub(1)], {1: jobs}, read_logs=False
        )
        run = self.first_run(document)
        for job in run["jobs"]:
            self.assertNotIn("tests_passed", job)
            self.assertNotIn("tests_total", job)
        self.assertNotIn("tests_error", run)
        logs.assert_not_called()


class LoadPreviousTests(unittest.TestCase):
    def test_reads_cache_from_local_file(self):
        data = valid_document()
        data["workflows"][0]["runs"][0]["jobs"] = [
            {"id": 11, "tests_passed": 3, "tests_total": 5},
            {"id": 12, "tests_passed": None, "tests_total": None},
            {"id": 13},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prev.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            cache = collect.load_previous(str(path))
        self.assertEqual(cache, {"11": (3, 5), "12": (None, None)})

    def test_ignores_counts_made_under_another_rule(self):
        data = valid_document()
        data["workflows"][0]["runs"][0]["jobs"] = [{"id": 11, "tests_passed": 3, "tests_total": 5}]
        self.assertEqual(collect.cache_from_data(data), {"11": (3, 5)})
        for version in (None, 0, collect.TESTS_RULE_VERSION + 1):
            other = dict(data, tests_rule_version=version)
            self.assertEqual(collect.cache_from_data(other), {}, version)

    def test_downloads_url_without_authorization(self):
        data = valid_document()
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["request"] = request
            return io.BytesIO(json.dumps(data).encode("utf-8"))

        with mock.patch("collect.urllib.request.urlopen", side_effect=fake_urlopen):
            cache = collect.load_previous("https://example.com/nightly-ci.json")
        self.assertEqual(cache, {})
        headers = {key.lower(): value for key, value in captured["request"].header_items()}
        self.assertNotIn("authorization", headers)

    def test_rejects_bad_previous_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(Exception):
                collect.load_previous(str(path))
            path.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
            with self.assertRaises(Exception):
                collect.load_previous(str(path))


class DownloadArchiveRetryTests(unittest.TestCase):
    def test_retries_interrupted_download_then_succeeds(self):
        sleeps = []
        empty_archive = io.BytesIO(b"PK\x05\x06" + b"\x00" * 18)
        with mock.patch(
            "collect.urllib.request.urlopen",
            side_effect=[http.client.IncompleteRead(b"partial"), empty_archive],
        ) as urlopen:
            data = collect.download_archive("https://example.test/log.zip", sleep=sleeps.append)
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(sleeps, [1])
        self.assertTrue(data.startswith(b"PK"))


if __name__ == "__main__":
    unittest.main()
