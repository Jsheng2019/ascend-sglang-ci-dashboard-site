# SGLang NPU Nightly CI Dashboard

A static status page for the four scheduled NPU workflows of `sgl-project/sglang` on the `main` branch: Nightly Test (NPU), Nightly PR Test (NPU), Coverage Collection (NPU) and Release Docker Images Nightly (NPU). It shows recent runs, pass rates, test counts, per-job results and a job-by-date status matrix. The page opens on the last 7 days; 14 and 30 days are one click away.

## Data source

Data comes from the GitHub REST API (Actions endpoints of `sgl-project/sglang`). `collect.py` writes the last 30 days of runs to `data/nightly-ci.json`. The cron schedule of each workflow is read from the workflow file in the upstream repository. The page is fully static: `site/app.js` fetches `data/nightly-ci.json` in the browser and does all filtering and calculations there.

Only runs triggered by a schedule or by hand are collected. Runs triggered by pull requests are not nightly runs.

## Test counts

The Tests Passed column counts test files, taken from each job's `Test Summary` log line. For a completed run the collector downloads one archive with all job logs (one API call) and reads these lines:

- `Test Summary: 29/29 passed`
- `Test Summary: total 11, passed 11, failed 0`

A job whose log has no such line counts as one test when it has a testing step (named `Run test`, `Run NPU unit tests` or similar). Jobs without one, such as image builds, count as nothing, and so do skipped and cancelled jobs.

The counts of a finished run never change, so each collection first reads the previously published data file and reuses the counts it already holds. Only runs that finished since the previous collection are downloaded again. When the previous file cannot be read, every finished run is downloaded again and the result is the same.

## How it works

- `.github/workflows/collect-and-publish.yml` runs every two hours, on manual dispatch, and on pushes to `main` that touch `site/**`, `collect.py` or the workflow file.
- It runs the unit tests, collects 30 days of data with `GH_TOKEN`, validates the file with `collect.py --check`, copies it to `site/data/`, and deploys `site/` to GitHub Pages.
- If collection or validation fails, the workflow stops and the previously deployed version stays online.
- One-time setup: in the repository settings, set the Pages source to GitHub Actions. The site is served at `https://jsheng2019.github.io/ascend-sglang-ci-dashboard-site/` and uses only relative asset paths.
- Front-end libraries (Bootstrap 5.3.0, Bootstrap Icons 1.11.0, Chart.js 4.4.0) are loaded from jsDelivr; there is no build step.

## Run the collector locally

```bash
export GH_TOKEN=<GitHub token with actions:read and contents:read>
python3 collect.py --days 30
python3 collect.py --check data/nightly-ci.json
python3 -m unittest discover -s tests
node --test tests/test_app.js
```

By default the collector reads the published data file to reuse test counts. Use `--previous FILE_OR_URL` to read another file or `--no-previous` to start without one. `--skip-logs` skips the log archives and writes no test counts.

To preview the page locally, copy the data into `site/` and serve that directory:

```bash
mkdir -p site/data
cp data/nightly-ci.json site/data/nightly-ci.json
python3 -m http.server -d site 8000
```

## Limitations

- Test counts are per test file. The list of failed tests and the reasons for failures are not collected.
- A job whose log has no `Test Summary` line counts as one test, as on the AMD dashboard.
- Only the last 30 days are published, and no history is kept: every collection replaces the previous data file.
- Runs whose jobs could not be fetched show "Job details unavailable" instead of job numbers. Runs whose log archive could not be read show "—" for Tests Passed.
- Copy as image, cause and fix PRs, daily reports, and per-author views are not implemented.
