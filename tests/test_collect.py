import base64
import io
import json
import os
import tempfile
import unittest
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
            {"id": 1, "head_branch": "main", "created_at": "2026-12-02T00:00:00Z"},
            {"id": 2, "head_branch": "feature", "created_at": "2026-12-02T00:00:00Z"},
            {"id": 3, "head_branch": "main", "created_at": "2026-11-30T00:00:00Z"},
            {"id": 4, "head_branch": "main", "created_at": "2026-12-01T00:00:00Z"},
            {"id": 5, "created_at": "2026-12-02T00:00:00Z"},
        ]
        kept = collect.filter_runs(runs, since=since)
        self.assertEqual([run["id"] for run in kept], [1, 4])

    def test_branch_only_when_since_missing(self):
        runs = [
            {"id": 1, "head_branch": "main"},
            {"id": 2, "head_branch": "other"},
        ]
        self.assertEqual([run["id"] for run in collect.filter_runs(runs)], [1])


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
                {"id": 1, "head_branch": "main", "created_at": "2026-12-01T00:00:00Z"},
                {"id": 2, "head_branch": "feature", "created_at": "2026-12-01T00:00:00Z"},
                {"id": 3, "head_branch": "main", "created_at": "2026-11-01T00:00:00Z"},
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
        run = {"head_branch": "main", "created_at": "2026-12-01T00:00:00Z"}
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
            ["nightly-test-npu.yml", "nightly-pr-test-npu.yml"],
        )
        self.assertEqual(
            [workflow["name"] for workflow in document["workflows"]],
            ["Nightly Test (NPU)", "Nightly PR Test (NPU)"],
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
        self.assertNotIn("jobs", first[1])
        self.assertIn("500", first[1]["jobs_error"])
        self.assertEqual(first[1]["summary"]["total"], 0)

        second = document["workflows"][1]["runs"]
        self.assertEqual([run["id"] for run in second], [3])
        self.assertEqual(second[0]["summary"]["skipped"], 1)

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
                    mock.patch("collect.collect", return_value=document) as mock_collect, \
                    redirect_stdout(io.StringIO()):
                code = collect.main(["--days", "7", "--output", str(output)])
            self.assertEqual(code, 0)
            mock_collect.assert_called_once_with(7, "tok")
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), document)

    def test_collection_failure_does_not_write_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nightly-ci.json"
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {"GH_TOKEN": "tok"}), \
                    mock.patch("collect.collect", side_effect=http_error(500)), \
                    redirect_stderr(stderr):
                code = collect.main(["--output", str(output)])
            self.assertNotEqual(code, 0)
            self.assertFalse(output.exists())
            self.assertIn("collection failed", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
