import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

REPOSITORY = "sgl-project/sglang"
API_BASE = "https://api.github.com"
WORKFLOWS = (
    ("nightly-test-npu.yml", "Nightly Test (NPU)"),
    ("nightly-pr-test-npu.yml", "Nightly PR Test (NPU)"),
)
PER_PAGE = 100
MAX_RETRIES = 3
REQUEST_TIMEOUT = 30
USER_AGENT = "ascend-sglang-ci-dashboard-collector"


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


def is_retryable_status(code, headers):
    # GitHub also reports primary and secondary rate limits as HTTP 403.
    if code == 403:
        return headers.get("X-RateLimit-Remaining") == "0" or headers.get("Retry-After") is not None
    return code == 429 or 500 <= code < 600


def fetch_json(url, token, sleep=time.sleep):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "Authorization": f"Bearer {token}",
    }
    for attempt in range(MAX_RETRIES + 1):
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                return json.load(response)
        except HTTPError as exc:
            if attempt == MAX_RETRIES or not is_retryable_status(exc.code, exc.headers):
                raise
        except (URLError, TimeoutError, ConnectionError):
            if attempt == MAX_RETRIES:
                raise
        sleep(2 ** attempt)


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


def collect(days, token, now=None):
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    workflows = []
    for workflow_file, workflow_name in WORKFLOWS:
        raw_runs = fetch_workflow_runs(workflow_file, since, token)
        runs = []
        for run in raw_runs:
            try:
                jobs = fetch_jobs(run["id"], token)
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
                runs.append(build_run(run, [], jobs_error=reason))
            else:
                runs.append(build_run(run, jobs))
        runs.sort(key=lambda run: run.get("run_started_at") or run.get("created_at") or "")
        schedule = fetch_schedule(workflow_file, token)
        entry = {"file": workflow_file, "name": workflow_name}
        if schedule is None:
            entry["schedule_error"] = "could not read workflow file"
        else:
            entry["schedule"] = schedule
        entry["runs"] = runs
        workflows.append(entry)
    return {
        "schema_version": 1,
        "generated_at": format_time(now),
        "repository": REPOSITORY,
        "window_days": days,
        "workflows": workflows,
    }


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
        runs = workflow.get("runs")
        if not isinstance(runs, list) or not runs:
            errors.append(f"{label}: runs must be a non-empty list")
            continue
        for run in runs:
            if not isinstance(run, dict):
                errors.append(f"{label}: each run must be an object")
                continue
            if "jobs" not in run and "jobs_error" not in run:
                run_id = run.get("id", "unknown")
                errors.append(f"{label}: run {run_id} has neither jobs nor jobs_error")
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

    try:
        document = collect(args.days, token)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
