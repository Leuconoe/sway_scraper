# Sway Media Scraper

Python CLI to download images/videos from public Microsoft Sway links and optionally save Word export (`.docx`) when export is allowed.

For Korean documentation, see [README.md](README.md).

## Key Features

- Two input modes: CLI URL arguments + `--urls-file`
- Per-Sway output folder: `date_title_lookupId`
- Korean titles preserved in folder names (unsafe path characters only sanitized)
- Duplicate prevention across runs: URL and/or content hash
- Download resilience: up to 3 retries for request failures (including HTTP 504)
- Logging: per-Sway `result_log.json`, batch `run_summary.json`
- Failure list: `failed_files.csv` (created only when failures exist)

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 sway_scraper.py --urls-file urls.example.txt -o output
```

## Usage Examples

Single URL:

```bash
python3 sway_scraper.py "https://sway.cloud.microsoft/howtosway_ko-KR" -o output
```

Multiple URLs via args:

```bash
python3 sway_scraper.py \
  "https://sway.cloud.microsoft/howtosway_ko-KR" \
  "https://sway.cloud.microsoft/universe_cheatsheet_ko-KR" \
  -o output
```

Multiple URLs via file:

```bash
python3 sway_scraper.py --urls-file urls.txt -o output
```

Args + file combined (merged and deduplicated):

```bash
python3 sway_scraper.py "https://sway.cloud.microsoft/howtosway_ko-KR" --urls-file urls.txt -o output
```

## Main Options

- `--max-workers 8`: parallel download workers
- `--timeout 30`: HTTP timeout (seconds)
- `--include-unknown`: also download non-image/video URLs found in model
- `--dedupe both`: duplicate mode (`none`, `url`, `hash`, `both`)
- `--skip-export-word`: disable Word export attempt

## Output Structure

```text
output/
  20260225_Title_howtosway_ko-KR/
    images/
    videos/
    exports/
      <title>.docx   # if export allowed
    result_log.json
    failed_files.csv # only when there are failed downloads
  download_index.json
  run_summary.json
```

- `download_index.json`: global dedupe index
- `result_log.json`: per-Sway download/export result
- `failed_files.csv`: per-Sway failed item list in CSV (only when failures exist)
- `run_summary.json`: batch execution summary

## Notes

- Works only for publicly accessible Sway links.
- If the owner blocks export, Word export is logged as skipped/failed.
- Some videos may be external embeds and not directly downloadable.
- `urls.txt` is ignored by Git to avoid leaking private links.
