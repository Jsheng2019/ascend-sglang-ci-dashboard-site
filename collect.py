import argparse
import base64
import http.client
import io
import json
import os
import re
import sys
import time
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

REPOSITORY = "sgl-project/sglang"
API_BASE = "https://api.github.com"
WORKFLOWS = (
    ("nightly-test-npu.yml", "Nightly Test (NPU)", "Nightly"),
    ("nightly-pr-test-npu.yml", "Nightly PR Test (NPU)", "Nightly PR Test"),
    ("coverage-collection-npu.yml", "Coverage Collection (NPU)", "Coverage"),
    ("release-docker-npu-nightly.yml", "Release Docker Images Nightly (NPU)", "Docker Images"),
)
ALLOWED_EVENTS = ("schedule", "workflow_dispatch")
PER_PAGE = 100
MAX_RETRIES = 3
REQUEST_TIMEOUT = 30
USER_AGENT = "ascend-sglang-ci-dashboard-collector"
# Bump when the rule that derives test counts changes, so that counts in an
# already published data file are not reused.
TESTS_RULE_VERSION = 1
PREVIOUS_DATA_URL = "https://jsheng2019.github.io/ascend-sglang-ci-dashboard-site/data/nightly-ci.json"
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_UNPACKED_BYTES = 2 * 1024 * 1024 * 1024
ARCHIVE_CHUNK_SIZE = 64 * 1024
REDIRECT_CODES = (301, 302, 303, 307, 308)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")
SUMMARY_PASSED_TOTAL_RE = re.compile(r"^Test Summary:\s*(\d+)\s*/\s*(\d+)\s+passed\b")
SUMMARY_COUNTS_RE = re.compile(
    r"^Test Summary:\s*total\s+(\d+)\s*,\s*passed\s+(\d+)\s*,\s*failed\s+(\d+)\b"
)


def parse_time(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def format_time(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def duration_seconds(start, end):
    start_time = parse_time(start)
    end_time = parse_time(end)
    if start_time is None or end_time is None:
        return None
    return int((end_time - start_time).total_seconds())


def summarize_jobs(jobs):
    summary = {"total": len(jobs), "success": 0, "failure": 0, "cancelled": 0, "skipped": 0}
    for job in jobs:
        conclusion = job.get("conclusion")
        if conclusion in ("success", "failure", "cancelled", "skipped"):
            summary[conclusion] += 1
    return summary


def filter_runs(runs, branch="main", since=None):
    kept = []
    for run in runs:
        if run.get("head_branch") != branch:
            continue
        if run.get("event") not in ALLOWED_EVENTS:
            continue
        if since is not None:
            created_at = parse_time(run.get("created_at"))
            if created_at is None or created_at < since:
                continue
        kept.append(run)
    return kept


def build_job(job):
    failed_step = next(
        (step.get("name") for step in job.get("steps") or [] if step.get("conclusion") == "failure"),
        None,
    )
    return {
        "id": job.get("id"),
        "name": job.get("name"),
        "status": job.get("status"),
        "conclusion": job.get("conclusion"),
        "started_at": job.get("started_at"),
        "completed_at": job.get("completed_at"),
        "duration_seconds": duration_seconds(job.get("started_at"), job.get("completed_at")),
        "runner_name": job.get("runner_name"),
        "runner_labels": job.get("runner_labels") or [],
        "html_url": job.get("html_url"),
        "failed_step": failed_step,
    }


def build_run(run, jobs, jobs_error=None):
    entry = {
        "id": run.get("id"),
        "run_number": run.get("run_number"),
        "run_attempt": run.get("run_attempt"),
        "event": run.get("event"),
        "status": run.get("status"),
        "conclusion": run.get("conclusion"),
        "created_at": run.get("created_at"),
        "run_started_at": run.get("run_started_at"),
        "updated_at": run.get("updated_at"),
        "head_sha": run.get("head_sha"),
        "html_url": run.get("html_url"),
        "duration_seconds": duration_seconds(run.get("run_started_at"), run.get("updated_at")),
        "summary": summarize_jobs(jobs),
    }
    if jobs_error is None:
        entry["jobs"] = [build_job(job) for job in jobs]
    else:
        entry["jobs_error"] = jobs_error
    return entry


# Upstream names the testing step "Run test", "Run NPU unit tests" or "Run test
# with coverage", so the name alone is a weak signal: a log with a summary line
# always wins over it.
TEST_STEP_RE = re.compile(r"^\s*Run\b.*\btests?\b", re.IGNORECASE)


def job_has_test_step(job):
    return any(
        isinstance(step, dict) and TEST_STEP_RE.match(str(step.get("name") or ""))
        for step in job.get("steps") or []
    )


def parse_log_timestamp(value):
    match = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z$", value)
    if not match:
        return None
    fraction = (match.group(2) or "")[:6].ljust(6, "0")
    try:
        parsed = datetime.strptime(f"{match.group(1)}.{fraction}", "%Y-%m-%dT%H:%M:%S.%f")
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc)


def parse_summary_line(line):
    if "Test Summary:" not in line:
        return None
    if "\x1b" in line:
        line = ANSI_RE.sub("", line)
    line = line.lstrip("\ufeff")
    match = TIMESTAMP_RE.match(line)
    if match:
        line = line[match.end():]
    line = line.lstrip("\ufeff").lstrip(" \t")
    if not line.startswith("Test Summary:"):
        return None
    match = SUMMARY_PASSED_TOTAL_RE.match(line)
    if match:
        passed = int(match.group(1))
        total = int(match.group(2))
        if passed > total:
            return None
        return passed, total
    match = SUMMARY_COUNTS_RE.match(line)
    if match:
        total = int(match.group(1))
        passed = int(match.group(2))
        if passed > total:
            return None
        return passed, total
    return None


def read_log_archive(data):
    entries = []
    unpacked = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename
            if name.rsplit("/", 1)[-1] == "system.txt":
                continue
            unpacked += info.file_size
            if unpacked > MAX_UNPACKED_BYTES:
                raise ValueError(f"log archive is larger than {MAX_UNPACKED_BYTES} bytes unpacked")
            passed = 0
            total = 0
            has_summary = False
            first_time = None
            with archive.open(info) as handle:
                for raw_line in handle:
                    unpacked += len(raw_line)
                    if unpacked > MAX_UNPACKED_BYTES:
                        raise ValueError(
                            f"log archive is larger than {MAX_UNPACKED_BYTES} bytes unpacked"
                        )
                    line = raw_line.decode("utf-8", errors="replace")
                    if first_time is None and "T" in line:
                        candidate = ANSI_RE.sub("", line) if "\x1b" in line else line
                        candidate = candidate.lstrip("\ufeff")
                        match = TIMESTAMP_RE.match(candidate)
                        if match:
                            first_time = parse_log_timestamp(match.group(0))
                    summary = parse_summary_line(line)
                    if summary is not None:
                        passed += summary[0]
                        total += summary[1]
                        has_summary = True
            entries.append(
                {
                    "name": name,
                    "passed": passed if has_summary else None,
                    "total": total if has_summary else None,
                    "has_summary": has_summary,
                    "first_time": first_time,
                }
            )
    return entries


def entry_segment(name):
    base = name
    if base.lower().endswith(".txt"):
        base = base[:-4]
    base = base.rsplit("/", 1)[-1].strip()
    index = base.rfind(" _ ")
    if index >= 0:
        base = base[index + 3:]
    return re.sub(r"^\d+_", "", base).strip()


def job_segment(name):
    return (name or "").rsplit(" / ", 1)[-1].strip()


def match_log_entries(entries, test_jobs):
    matched = {}
    used_entries = set()

    entry_segments = [entry_segment(entry["name"]) for entry in entries]
    job_segments = [job_segment(job.get("name")) for job in test_jobs]

    entries_by_segment = {}
    for index, segment in enumerate(entry_segments):
        if segment:
            entries_by_segment.setdefault(segment, []).append(index)
    jobs_by_segment = {}
    for index, segment in enumerate(job_segments):
        if segment:
            jobs_by_segment.setdefault(segment, []).append(index)
    for segment, job_indexes in jobs_by_segment.items():
        entry_indexes = entries_by_segment.get(segment, [])
        if len(job_indexes) == 1 and len(entry_indexes) == 1:
            matched[job_indexes[0]] = entries[entry_indexes[0]]
            used_entries.add(entry_indexes[0])

    remaining_jobs = [index for index in range(len(test_jobs)) if index not in matched]
    remaining_entries = [index for index in range(len(entries)) if index not in used_entries]
    entry_candidates = {}
    job_candidates = {}
    for entry_index in remaining_entries:
        entry_seg = entry_segments[entry_index]
        if not entry_seg:
            continue
        for job_index in remaining_jobs:
            job_seg = job_segments[job_index]
            if not job_seg:
                continue
            if entry_seg.startswith(job_seg) or job_seg.startswith(entry_seg):
                entry_candidates.setdefault(entry_index, []).append(job_index)
                job_candidates.setdefault(job_index, []).append(entry_index)
    for entry_index, job_indexes in entry_candidates.items():
        if len(job_indexes) == 1:
            job_index = job_indexes[0]
            if len(job_candidates[job_index]) == 1:
                matched[job_index] = entries[entry_index]
                used_entries.add(entry_index)

    remaining_jobs = [index for index in range(len(test_jobs)) if index not in matched]
    remaining_entries = [
        index
        for index in range(len(entries))
        if index not in used_entries and entries[index].get("has_summary")
    ]
    epoch = datetime.min.replace(tzinfo=timezone.utc)

    def entry_key(index):
        value = entries[index].get("first_time")
        return (value is None, value or epoch, index)

    def job_key(index):
        value = parse_time(test_jobs[index].get("started_at"))
        return (value is None, value or epoch, index)

    remaining_entries.sort(key=entry_key)
    remaining_jobs.sort(key=job_key)
    # Jobs with a testing step get the leftover logs first.
    remaining_jobs.sort(key=lambda index: not job_has_test_step(test_jobs[index]))
    for entry_index, job_index in zip(remaining_entries, remaining_jobs):
        matched[job_index] = entries[entry_index]
        used_entries.add(entry_index)

    return matched


def is_retryable_status(code, headers):
    # GitHub also reports primary and secondary rate limits as HTTP 403.
    if code == 403:
        return headers.get("X-RateLimit-Remaining") == "0" or headers.get("Retry-After") is not None
    return code == 429 or 500 <= code < 600


def retry_request(attempt, sleep=time.sleep):
    for attempt_number in range(MAX_RETRIES + 1):
        try:
            return attempt()
        except HTTPError as exc:
            if attempt_number == MAX_RETRIES or not is_retryable_status(exc.code, exc.headers):
                raise
        except (URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            if attempt_number == MAX_RETRIES:
                raise
        sleep(2 ** attempt_number)


def fetch_json(url, token, sleep=time.sleep):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "Authorization": f"Bearer {token}",
    }

    def attempt():
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return json.load(response)

    return retry_request(attempt, sleep)


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_logs_location(run_id, token, sleep=time.sleep):
    url = f"{API_BASE}/repos/{REPOSITORY}/actions/runs/{run_id}/logs"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "Authorization": f"Bearer {token}",
    }
    opener = urllib.request.build_opener(NoRedirectHandler)

    def attempt():
        request = urllib.request.Request(url, headers=headers)
        try:
            with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                raise ValueError(f"expected a redirect, got HTTP {response.status}")
        except HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers is not None else None
            if exc.code in REDIRECT_CODES and location:
                return location
            raise

    return retry_request(attempt, sleep)


def download_archive(url, sleep=time.sleep):
    headers = {"User-Agent": USER_AGENT}

    def attempt():
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            chunks = []
            total = 0
            while True:
                chunk = response.read(ARCHIVE_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    raise ValueError(f"log archive is larger than {MAX_ARCHIVE_BYTES} bytes")
                chunks.append(chunk)
            return b"".join(chunks)

    return retry_request(attempt, sleep)


def fetch_log_entries(run_id, token):
    location = request_logs_location(run_id, token)
    data = download_archive(location)
    return read_log_archive(data)


def apply_test_counts(entry, raw_run, raw_jobs, token, cache, stats):
    jobs = entry.get("jobs")
    if not jobs or raw_run.get("status") != "completed":
        return
    test_flags = [job_has_test_step(job) for job in raw_jobs]
    if len(test_flags) != len(jobs):
        test_flags = [False] * len(jobs)
    if not any(test_flags):
        for job in jobs:
            job["tests_passed"] = 0
            job["tests_total"] = 0
            cache[str(job.get("id"))] = (0, 0)
        return
    if all(str(job.get("id")) in cache for job in jobs):
        for job in jobs:
            passed, total = cache[str(job.get("id"))]
            job["tests_passed"] = passed
            job["tests_total"] = total
        stats["cached_runs"] = stats.get("cached_runs", 0) + 1
        return
    try:
        entries = fetch_log_entries(raw_run["id"], token)
        matched = match_log_entries(entries, jobs)
    except Exception as exc:
        entry["tests_error"] = str(exc) or type(exc).__name__
        stats["tests_error_runs"] = stats.get("tests_error_runs", 0) + 1
        return
    stats["archives_read"] = stats.get("archives_read", 0) + 1
    for index, (job, is_test) in enumerate(zip(jobs, test_flags)):
        log = matched.get(index)
        if log is not None and log.get("has_summary"):
            passed, total = log["passed"], log["total"]
        elif is_test:
            # The job ran tests but printed no summary: one test, as on the AMD dashboard.
            passed, total = None, None
        else:
            passed, total = 0, 0
        job["tests_passed"] = passed
        job["tests_total"] = total
        cache[str(job.get("id"))] = (passed, total)


def parse_crons(text):
    crons = []
    for match in re.finditer(r"""cron:\s*(?:["']([^"']+)["']|([^\n#]+))""", text):
        value = (match.group(1) or match.group(2) or "").strip()
        if value:
            crons.append(value)
    return crons


def fetch_schedule(workflow_file, token):
    url = f"{API_BASE}/repos/{REPOSITORY}/contents/.github/workflows/{workflow_file}"
    try:
        data = fetch_json(url, token)
        content = data.get("content") if isinstance(data, dict) else None
        if not isinstance(content, str):
            raise ValueError("missing content")
        text = base64.b64decode(content).decode("utf-8", errors="replace")
    except Exception:
        return None
    return parse_crons(text)


def fetch_workflow_runs(workflow_file, since, token):
    runs = []
    page = 1
    while True:
        params = [
            ("branch", "main"),
            ("per_page", PER_PAGE),
            ("created", f">={format_time(since)}"),
        ]
        if page > 1:
            params.append(("page", page))
        url = f"{API_BASE}/repos/{REPOSITORY}/actions/workflows/{workflow_file}/runs?{urlencode(params)}"
        batch = fetch_json(url, token).get("workflow_runs", [])
        runs.extend(batch)
        if len(batch) < PER_PAGE:
            break
        page += 1
    return filter_runs(runs, since=since)


def fetch_jobs(run_id, token):
    jobs = []
    page = 1
    while True:
        params = [("per_page", PER_PAGE)]
        if page > 1:
            params.append(("page", page))
        url = f"{API_BASE}/repos/{REPOSITORY}/actions/runs/{run_id}/jobs?{urlencode(params)}"
        data = fetch_json(url, token)
        batch = data.get("jobs", [])
        jobs.extend(batch)
        total = data.get("total_count")
        if len(batch) < PER_PAGE or (total is not None and len(jobs) >= total):
            break
        page += 1
    return jobs


def cache_from_data(data):
    if not isinstance(data, dict):
        raise ValueError("previous data must be a JSON object")
    workflows = data.get("workflows")
    if not isinstance(workflows, list):
        raise ValueError("previous data has no workflows list")
    cache = {}
    if data.get("tests_rule_version") != TESTS_RULE_VERSION:
        return cache
    for workflow in workflows:
        if not isinstance(workflow, dict):
            continue
        runs = workflow.get("runs")
        if not isinstance(runs, list):
            continue
        for run in runs:
            if not isinstance(run, dict):
                continue
            jobs = run.get("jobs")
            if not isinstance(jobs, list):
                continue
            for job in jobs:
                if not isinstance(job, dict) or "tests_total" not in job:
                    continue
                job_id = job.get("id")
                if job_id is None:
                    continue
                cache[str(job_id)] = (job.get("tests_passed"), job.get("tests_total"))
    return cache


def load_previous(source):
    if source.startswith("http://") or source.startswith("https://"):
        request = urllib.request.Request(source, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            data = json.load(response)
    else:
        with open(source, encoding="utf-8") as handle:
            data = json.load(handle)
    return cache_from_data(data)


def collect(days, token, now=None, cache=None, read_logs=True, stats=None):
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    if cache is None:
        cache = {}
    if stats is None:
        stats = {}
    stats.update({"runs": 0, "archives_read": 0, "cached_runs": 0, "tests_error_runs": 0})
    workflows = []
    for workflow_file, workflow_name, workflow_label in WORKFLOWS:
        raw_runs = fetch_workflow_runs(workflow_file, since, token)
        runs = []
        for run in raw_runs:
            try:
                jobs = fetch_jobs(run["id"], token)
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
                runs.append(build_run(run, [], jobs_error=reason))
            else:
                entry = build_run(run, jobs)
                if read_logs:
                    apply_test_counts(entry, run, jobs, token, cache, stats)
                runs.append(entry)
        stats["runs"] += len(runs)
        runs.sort(key=lambda run: run.get("run_started_at") or run.get("created_at") or "")
        schedule = fetch_schedule(workflow_file, token)
        entry = {"file": workflow_file, "name": workflow_name}
        if schedule is None:
            entry["schedule_error"] = "could not read workflow file"
        else:
            entry["schedule"] = schedule
        entry["label"] = workflow_label
        entry["runs"] = runs
        workflows.append(entry)
    return {
        "schema_version": 1,
        "tests_rule_version": TESTS_RULE_VERSION,
        "generated_at": format_time(now),
        "repository": REPOSITORY,
        "window_days": days,
        "workflows": workflows,
    }


def validate_test_counts(where, job):
    has_passed = "tests_passed" in job
    has_total = "tests_total" in job
    if has_passed != has_total:
        return [f"{where}: tests_passed and tests_total must be both present or both absent"]
    if not has_passed:
        return []
    passed = job["tests_passed"]
    total = job["tests_total"]
    if passed is None and total is None:
        return []
    if type(passed) is not int or type(total) is not int:
        return [f"{where}: tests_passed and tests_total must both be integers or both null"]
    if passed < 0 or total < 0:
        return [f"{where}: tests_passed and tests_total must not be negative"]
    if passed > total:
        return [f"{where}: tests_passed must not exceed tests_total"]
    return []


def validate_data(data):
    if not isinstance(data, dict):
        return ["data must be a JSON object"]
    errors = []
    version = data.get("schema_version")
    if type(version) is not int or version != 1:
        errors.append(f"schema_version must be 1 (got {version!r})")
    workflows = data.get("workflows")
    if not isinstance(workflows, list) or not workflows:
        errors.append("workflows must be a non-empty list")
        return errors
    for index, workflow in enumerate(workflows):
        if not isinstance(workflow, dict):
            errors.append(f"workflows[{index}] must be an object")
            continue
        label = workflow.get("file") or f"workflows[{index}]"
        if "schedule" in workflow:
            schedule = workflow["schedule"]
            if not isinstance(schedule, list) or not all(isinstance(item, str) for item in schedule):
                errors.append(f"{label}: schedule must be a list of strings")
        if "schedule_error" in workflow:
            schedule_error = workflow["schedule_error"]
            if not isinstance(schedule_error, str) or not schedule_error:
                errors.append(f"{label}: schedule_error must be a non-empty string")
        if "label" in workflow:
            workflow_label = workflow["label"]
            if not isinstance(workflow_label, str) or not workflow_label:
                errors.append(f"{label}: label must be a non-empty string")
        runs = workflow.get("runs")
        if not isinstance(runs, list) or not runs:
            errors.append(f"{label}: runs must be a non-empty list")
            continue
        for run in runs:
            if not isinstance(run, dict):
                errors.append(f"{label}: each run must be an object")
                continue
            run_id = run.get("id", "unknown")
            if "jobs" not in run and "jobs_error" not in run:
                errors.append(f"{label}: run {run_id} has neither jobs nor jobs_error")
            if "tests_error" in run:
                tests_error = run["tests_error"]
                if not isinstance(tests_error, str) or not tests_error:
                    errors.append(f"{label}: run {run_id}: tests_error must be a non-empty string")
            jobs = run.get("jobs")
            if not isinstance(jobs, list):
                continue
            for job_index, job in enumerate(jobs):
                if not isinstance(job, dict):
                    errors.append(f"{label}: run {run_id}: job {job_index} must be an object")
                    continue
                where = f"{label}: run {run_id}: job {job.get('id', job_index)}"
                errors.extend(validate_test_counts(where, job))
    return errors


def check_file(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: cannot read {path}: {exc}", file=sys.stderr)
        return 1
    errors = validate_data(data)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"{path}: ok")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Collect nightly NPU CI data from GitHub Actions.")
    parser.add_argument("--days", type=int, default=30, help="days of history to collect (default: 30)")
    parser.add_argument("--output", default="data/nightly-ci.json", help="output JSON file")
    parser.add_argument("--check", metavar="FILE", help="validate an existing data file and exit")
    parser.add_argument(
        "--previous",
        default=PREVIOUS_DATA_URL,
        metavar="SRC",
        help="URL or path of the previous data file used as a cache (default: the published data file)",
    )
    parser.add_argument("--no-previous", action="store_true", help="start with an empty cache")
    parser.add_argument("--skip-logs", action="store_true", help="do not read log archives or write test counts")
    args = parser.parse_args(argv)

    if args.check:
        return check_file(args.check)

    token = os.environ.get("GH_TOKEN")
    if not token:
        print("error: GH_TOKEN environment variable is not set", file=sys.stderr)
        return 1
    if args.days <= 0:
        print("error: --days must be positive", file=sys.stderr)
        return 1

    cache = {}
    if not args.no_previous and not args.skip_logs:
        try:
            cache = load_previous(args.previous)
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            print(
                f"warning: could not load previous data from {args.previous}: {reason}",
                file=sys.stderr,
            )
            cache = {}

    stats = {}
    try:
        document = collect(
            args.days,
            token,
            cache=cache,
            read_logs=not args.skip_logs,
            stats=stats,
        )
    except Exception as exc:
        print(f"error: collection failed: {exc}", file=sys.stderr)
        return 1

    output_path = Path(args.output)
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"error: cannot write {output_path}: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {output_path}")
    print(
        f"runs: {stats.get('runs', 0)}, log archives read: {stats.get('archives_read', 0)}, "
        f"runs from cache: {stats.get('cached_runs', 0)}, "
        f"runs with tests_error: {stats.get('tests_error_runs', 0)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
