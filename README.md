# SGLang NPU Nightly CI Dashboard

A static status page for the two NPU nightly workflows of `sgl-project/sglang` on the `main` branch: Nightly Test (NPU) and Nightly PR Test (NPU). It shows recent runs, pass rates, per-job results and a job-by-date status matrix.

## Data source

Data comes from the GitHub REST API (Actions endpoints of `sgl-project/sglang`). `collect.py` writes the last 30 days of runs to `data/nightly-ci.json`. The cron schedule of each workflow is read from the workflow file in the upstream repository. The page is fully static: `site/app.js` fetches `data/nightly-ci.json` in the browser and does all filtering and calculations there.

## How it works

- `.github/workflows/collect-and-publish.yml` runs every two hours, on manual dispatch, and on pushes to `main` that touch `site/**` or the workflow file.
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

To preview the page locally, copy the data into `site/` and serve that directory:

```bash
mkdir -p site/data
cp data/nightly-ci.json site/data/nightly-ci.json
python3 -m http.server -d site 8000
```

## Limitations of the first version

- The page counts workflow jobs, not individual test cases; the Tests Passed column always shows "—".
- Only the last 30 days are published, and no history is kept: every collection replaces the previous data file.
- Runs whose jobs could not be fetched show "Job details unavailable" instead of job numbers.
- Copy as image, cause and fix PRs, daily reports, and per-author views are not implemented.
