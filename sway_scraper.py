#!/usr/bin/env python3
import argparse
import csv
import hashlib
import json
import mimetypes
import re
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, TypeGuard
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse

import requests


USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download media from one or more public Microsoft Sway links."
    )
    _ = parser.add_argument("urls", nargs="*", help="One or more public Sway URLs")
    _ = parser.add_argument(
        "--urls-file",
        help="Text file containing Sway URLs (one per line, # comments allowed)",
    )
    _ = parser.add_argument(
        "-o",
        "--output",
        default="downloads",
        help="Output root directory (default: downloads)",
    )
    _ = parser.add_argument(
        "--max-workers",
        type=int,
        default=8,
        help="Concurrent download workers per Sway (default: 8)",
    )
    _ = parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="HTTP timeout in seconds (default: 30)",
    )
    _ = parser.add_argument(
        "--include-unknown",
        action="store_true",
        help="Also download unknown URL assets, not only image/video",
    )
    _ = parser.add_argument(
        "--dedupe",
        choices=["none", "url", "hash", "both"],
        default="both",
        help="Cross-run duplicate prevention strategy (default: both)",
    )
    _ = parser.add_argument(
        "--skip-export-word",
        action="store_true",
        help="Do not try Sway Word export API",
    )
    args = parser.parse_args()
    if not args.urls and not args.urls_file:
        parser.error("Provide at least one URL or --urls-file")
    return args


def extract_urls_from_file(file_path: Path) -> list[str]:
    urls: list[str] = []
    for line in file_path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        urls.append(text)
    return urls


def normalize_url_inputs(urls: list[str], urls_file: str | None) -> list[str]:
    merged = list(urls)
    if urls_file:
        merged.extend(extract_urls_from_file(Path(urls_file).expanduser().resolve()))

    final_urls: list[str] = []
    seen: set[str] = set()
    for value in merged:
        url = value.strip()
        if not url:
            continue
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            continue
        normalized = urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", parsed.query, ""))
        if normalized in seen:
            continue
        seen.add(normalized)
        final_urls.append(normalized)
    return final_urls


def extract_lookup_id(url: str) -> str:
    parsed = urlparse(url)
    parts = [piece for piece in parsed.path.split("/") if piece]
    if not parts:
        raise ValueError(f"Cannot extract Sway lookup id from URL: {url}")
    if parts[0] == "s" and len(parts) >= 2:
        return parts[1]
    return parts[0]


def extract_json_between(html: str, start_marker: str, end_marker: str) -> dict[str, object]:
    pattern = re.escape(start_marker) + r"(\{.*?\})" + re.escape(end_marker)
    match = re.search(pattern, html, flags=re.S)
    if not match:
        raise RuntimeError(f"Could not locate JSON block: {start_marker} ... {end_marker}")
    loaded = json.loads(match.group(1))
    if not isinstance(loaded, dict):
        raise RuntimeError("Expected JSON object block")
    return loaded


def walk_values(obj: object) -> Iterator[object]:
    if isinstance(obj, dict):
        for value in obj.values():
            yield from walk_values(value)
        return
    if isinstance(obj, list):
        for value in obj:
            yield from walk_values(value)
        return
    yield obj


def is_http_url(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and (value.startswith("http://") or value.startswith("https://"))


def as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return default
    return default


def guess_kind_from_url(url: str) -> str:
    lowered = url.lower()
    path = urlparse(url).path.lower()
    if "/images/" in path:
        return "image"
    if "/videos/" in path:
        return "video"
    if any(lowered.endswith(ext) for ext in [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic"]):
        return "image"
    if any(lowered.endswith(ext) for ext in [".mp4", ".mov", ".webm", ".m4v", ".avi", ".m3u8"]):
        return "video"
    if any(host in lowered for host in ["youtube.com", "youtu.be", "vimeo.com"]):
        return "video"
    return "unknown"


def tweak_image_quality(url: str) -> str:
    parsed = urlparse(url)
    if "/images/" not in parsed.path:
        return url
    query = parse_qs(parsed.query)
    query["quality"] = ["2560"]
    new_query = urlencode(query, doseq=True)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))


def safe_ext_from_content_type(content_type: str) -> str:
    ctype = content_type.split(";")[0].strip().lower()
    ext = mimetypes.guess_extension(ctype) or ""
    if ext == ".jpe":
        return ".jpg"
    return ext


def sanitize_name(value: str) -> str:
    cleaned = re.sub(r"[\x00-\x1f<>:\"/\\|?*]+", "_", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".")
    return cleaned


def normalize_folder_title(value: str) -> str:
    cleaned = sanitize_name(value)
    cleaned = cleaned.replace(" ", "_")
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned


def file_name_for(url: str, idx: int, kind: str, content_type: str) -> str:
    path = urlparse(url).path
    last = Path(path).name or f"asset_{idx:04d}"
    base = sanitize_name(last) or f"asset_{idx:04d}"
    ext = Path(base).suffix
    if ext:
        return base
    guessed = safe_ext_from_content_type(content_type)
    if guessed:
        return f"{base}{guessed}"
    if kind == "image":
        return f"{base}.jpg"
    if kind == "video":
        return f"{base}.mp4"
    return f"{base}.bin"


def extract_date_candidates(obj: object) -> list[str]:
    date_pattern = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}:\d{2})?")
    found: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            key_l = str(key).lower()
            if isinstance(value, str) and any(token in key_l for token in ["date", "time", "create", "modify", "publish"]):
                for matched in date_pattern.findall(value):
                    found.append(matched)
            found.extend(extract_date_candidates(value))
        return found
    if isinstance(obj, list):
        for value in obj:
            found.extend(extract_date_candidates(value))
        return found
    return found


def build_story_folder_name(
    lookup_id: str,
    story_settings: dict[str, object],
    model: dict[str, object],
) -> str:
    title_raw = str(story_settings.get("PageTitle") or "untitled")
    title = normalize_folder_title(title_raw) or "untitled"
    date_candidates = extract_date_candidates(story_settings)
    date_candidates.extend(extract_date_candidates(model))
    if date_candidates:
        date_part = date_candidates[0][:10].replace("-", "")
    else:
        date_part = datetime.now().strftime("%Y%m%d")
    return f"{date_part}_{title}_{lookup_id}"


def build_sway_get_request(
    lookup_id: str,
    common_settings: dict[str, object],
    story_settings: dict[str, object],
) -> tuple[str, dict[str, str], dict[str, object]]:
    client_version = story_settings.get("ClientVersion")
    story_id = story_settings.get("StoryId")
    user_session = common_settings.get("UserSessionId")
    anon_user = common_settings.get("AnonUserId")
    canary = common_settings.get("Canary")
    if not all([client_version, story_id, user_session, anon_user, canary]):
        raise RuntimeError("Required Sway settings are missing from page data")

    endpoint = f"https://sway.cloud.microsoft/s/{lookup_id}/get?currentClientVersion={client_version}"
    headers: dict[str, str] = {
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "X-StoryId": str(story_id),
        "X-LookupId": lookup_id,
        "X-WebClientVersion": str(client_version),
        "X-UserSessionId": str(user_session),
        "anonuserid": str(anon_user),
        "User-Agent": USER_AGENT,
    }
    canary_header = str(common_settings.get("CanaryHeader") or "X-Key")
    headers[canary_header] = str(canary)

    payload: dict[str, object] = {
        "clientDevice": str(common_settings.get("ClientDevice") or "Desktop"),
        "width": 1920,
        "height": 1080,
        "isAccessibleMode": "",
        "inEmbedHostMode": "",
        "returnPerformanceDetails": "false",
        "viewOptionOverrides": "{}",
        "isEmbedded": "false",
        "countView": "true",
    }
    return endpoint, headers, payload


def load_global_index(index_path: Path) -> dict[str, dict[str, str]]:
    if not index_path.exists():
        return {"by_url": {}, "by_hash": {}}
    loaded: Any = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        return {"by_url": {}, "by_hash": {}}
    by_url_raw = loaded.get("by_url")
    by_hash_raw = loaded.get("by_hash")
    by_url = by_url_raw if isinstance(by_url_raw, dict) else {}
    by_hash = by_hash_raw if isinstance(by_hash_raw, dict) else {}
    return {
        "by_url": {str(k): str(v) for k, v in by_url.items()},
        "by_hash": {str(k): str(v) for k, v in by_hash.items()},
    }


def save_global_index(index_path: Path, index: dict[str, dict[str, str]]) -> None:
    payload = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "by_url": index["by_url"],
        "by_hash": index["by_hash"],
    }
    index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def download_one(
    session: requests.Session,
    item: tuple[int, str, str],
    out_dir: Path,
    referer: str,
    timeout: int,
    retries: int = 3,
) -> dict[str, object]:
    idx, kind, url = item
    result: dict[str, object] = {
        "index": idx,
        "kind": kind,
        "url": url,
        "status": "failed",
        "file": "",
        "bytes": 0,
        "sha256": "",
        "content_type": "",
        "error": "",
        "attempts": 0,
    }
    req_url = tweak_image_quality(url) if kind == "image" else url
    headers = {"User-Agent": USER_AGENT, "Referer": referer}
    attempt_errors: list[str] = []

    for attempt in range(1, retries + 2):
        result["attempts"] = attempt
        try:
            response = session.get(req_url, headers=headers, timeout=timeout, stream=True)
            if response.status_code >= 400:
                attempt_errors.append(f"attempt {attempt}: HTTP {response.status_code}")
                response.close()
                if attempt <= retries:
                    time.sleep(min(2 ** (attempt - 1), 4))
                    continue
                result["error"] = "; ".join(attempt_errors)
                return result

            content_type = response.headers.get("content-type", "")
            result["content_type"] = content_type
            file_name = file_name_for(req_url, idx, kind, content_type)
            kind_folder = f"{kind}s" if kind != "unknown" else "unknowns"
            kind_dir = out_dir / kind_folder
            kind_dir.mkdir(parents=True, exist_ok=True)
            target = kind_dir / f"{idx:04d}_{file_name}"

            hasher = hashlib.sha256()
            total = 0
            with target.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=1024 * 64):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    hasher.update(chunk)
                    total += len(chunk)

            response.close()
            result["status"] = "ok"
            result["file"] = str(target)
            result["bytes"] = total
            result["sha256"] = hasher.hexdigest()
            result["error"] = ""
            return result
        except requests.RequestException as exc:
            attempt_errors.append(f"attempt {attempt}: {exc}")
            if attempt <= retries:
                time.sleep(min(2 ** (attempt - 1), 4))
                continue
            result["error"] = "; ".join(attempt_errors)
            return result

    result["error"] = "; ".join(attempt_errors)
    return result


def should_dedupe_url(mode: str) -> bool:
    return mode in {"url", "both"}


def should_dedupe_hash(mode: str) -> bool:
    return mode in {"hash", "both"}


def try_export_word(
    session: requests.Session,
    sway_url: str,
    lookup_id: str,
    story_title: str,
    common_settings: dict[str, object],
    story_settings: dict[str, object],
    exports_dir: Path,
    timeout: int,
) -> dict[str, object]:
    result: dict[str, object] = {
        "status": "skipped",
        "file": "",
        "reason": "",
    }
    if bool(story_settings.get("AuthorBlockExport")):
        result["reason"] = "author_block_export"
        return result

    base = urlparse(sway_url)
    base_url = f"{base.scheme}://{base.netloc}"
    output_type_export = 0
    file_type_docx = 0

    allow_url = f"{base_url}/s/{lookup_id}/exportstoryallowed"
    export_url = f"{base_url}/s/{lookup_id}/exportstory"
    status_url = f"{base_url}/s/{lookup_id}/exportstorystatus"

    headers = {
        "Content-Type": "application/json; charset=UTF-8",
        "User-Agent": USER_AGENT,
        "Referer": sway_url,
    }

    allow_payload = {"outputType": output_type_export}
    allow_resp = session.post(allow_url, json=allow_payload, headers=headers, timeout=timeout)
    if allow_resp.status_code >= 400:
        result["reason"] = f"allow_http_{allow_resp.status_code}"
        return result

    export_payload = {"fileType": file_type_docx, "outputType": output_type_export}
    export_resp = session.post(export_url, json=export_payload, headers=headers, timeout=timeout)
    if export_resp.status_code >= 400:
        result["reason"] = f"export_http_{export_resp.status_code}"
        return result

    export_meta: Any = export_resp.json()
    if not isinstance(export_meta, dict):
        result["reason"] = "invalid_export_meta"
        return result

    etag = export_meta.get("eTag")
    cache_version = export_meta.get("cacheVersion")
    if not etag or cache_version is None:
        result["reason"] = "missing_etag_or_cache_version"
        return result

    poll_limit = as_int(common_settings.get("ExportStoryMaxPollingRequestsCount"), default=40)
    poll_delay_ms = as_int(common_settings.get("ExportStoryPollingRequestsDelay"), default=5000)
    status_payload = {
        "fileType": file_type_docx,
        "outputType": output_type_export,
        "eTag": etag,
        "cacheVersion": cache_version,
    }

    ready = False
    for _ in range(max(1, poll_limit)):
        status_resp = session.post(status_url, json=status_payload, headers=headers, timeout=timeout)
        if status_resp.status_code == 200:
            ready = True
            break
        if status_resp.status_code >= 400:
            result["reason"] = f"status_http_{status_resp.status_code}"
            return result
        time.sleep(max(0.1, poll_delay_ms / 1000.0))

    if not ready:
        result["reason"] = "export_timeout"
        return result

    safe_title = sanitize_name(story_title) or lookup_id
    file_name = f"{safe_title}.docx"
    get_url = (
        f"{base_url}/s/{lookup_id}/exportstoryget"
        f"?fileType={file_type_docx}&outputType={output_type_export}"
        f"&etag={quote(str(etag), safe='')}&cacheVersion={quote(str(cache_version), safe='')}"
        f"&filename={quote(file_name, safe='')}"
    )
    docx_resp = session.get(get_url, headers={"User-Agent": USER_AGENT, "Referer": sway_url}, timeout=timeout, stream=True)
    if docx_resp.status_code >= 400:
        result["reason"] = f"get_http_{docx_resp.status_code}"
        return result

    content_type = (docx_resp.headers.get("content-type") or "").lower()
    if "word" not in content_type and "officedocument" not in content_type and "octet-stream" not in content_type:
        result["reason"] = f"unexpected_content_type:{content_type}"
        return result

    exports_dir.mkdir(parents=True, exist_ok=True)
    target = exports_dir / file_name
    with target.open("wb") as handle:
        for chunk in docx_resp.iter_content(chunk_size=1024 * 64):
            if chunk:
                _ = handle.write(chunk)

    result["status"] = "ok"
    result["file"] = str(target)
    result["reason"] = ""
    return result


def process_one_sway(
    sway_url: str,
    output_root: Path,
    timeout: int,
    max_workers: int,
    include_unknown: bool,
    dedupe_mode: str,
    index: dict[str, dict[str, str]],
    export_word: bool,
) -> dict[str, object]:
    lookup_id = extract_lookup_id(sway_url)
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    html_resp = session.get(sway_url, timeout=timeout)
    html_resp.raise_for_status()
    html = html_resp.text

    common_settings = extract_json_between(html, "var CommonSettings=", ";var StoryPageSettings=")
    story_settings = extract_json_between(html, "var StoryPageSettings=", ";var IsProductionEnvironment=")

    endpoint, headers, payload = build_sway_get_request(lookup_id, common_settings, story_settings)
    model_resp = session.post(endpoint, data=payload, headers=headers, timeout=timeout)
    model_resp.raise_for_status()
    model = model_resp.json()
    if not isinstance(model, dict):
        raise RuntimeError("Unexpected story model payload")

    folder_name = build_story_folder_name(lookup_id, story_settings, model)
    sway_dir = output_root / folder_name
    exports_dir = sway_dir / "exports"
    sway_dir.mkdir(parents=True, exist_ok=True)

    all_urls: set[str] = set()
    for value in walk_values(model):
        if is_http_url(value):
            all_urls.add(value)

    candidates: list[tuple[str, str]] = []
    for url in sorted(all_urls):
        kind = guess_kind_from_url(url)
        if kind in {"image", "video"}:
            candidates.append((kind, url))
        elif include_unknown:
            candidates.append(("unknown", url))

    jobs = [(i + 1, kind, url) for i, (kind, url) in enumerate(candidates)]
    results: list[dict[str, object]] = []

    futures = {}
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        for item in jobs:
            idx, kind, url = item
            if should_dedupe_url(dedupe_mode):
                existing = index["by_url"].get(url)
                if existing and Path(existing).exists():
                    results.append(
                        {
                            "index": idx,
                            "kind": kind,
                            "url": url,
                            "status": "skipped_duplicate_url",
                            "file": existing,
                            "bytes": 0,
                            "sha256": "",
                            "content_type": "",
                            "error": "",
                        }
                    )
                    continue
            futures[pool.submit(download_one, session, item, sway_dir, sway_url, timeout)] = item

        for future in as_completed(futures):
            result = future.result()
            status = str(result.get("status") or "")
            url = str(result.get("url") or "")
            downloaded_file = str(result.get("file") or "")
            sha256 = str(result.get("sha256") or "")

            if status == "ok" and should_dedupe_hash(dedupe_mode) and sha256:
                existing_for_hash = index["by_hash"].get(sha256)
                if existing_for_hash and Path(existing_for_hash).exists() and downloaded_file != existing_for_hash:
                    if downloaded_file and Path(downloaded_file).exists():
                        Path(downloaded_file).unlink()
                    result["status"] = "skipped_duplicate_hash"
                    result["file"] = existing_for_hash
                    result["bytes"] = 0
                else:
                    index["by_hash"][sha256] = downloaded_file

            if url and str(result.get("file") or ""):
                index["by_url"][url] = str(result["file"])

            results.append(result)

    results.sort(key=lambda row: as_int(row.get("index"), default=0))

    log_json = sway_dir / "result_log.json"
    failed_csv_path = sway_dir / "failed_files.csv"
    failed_csv = ""
    failed_rows = [row for row in results if row.get("status") == "failed"]
    if failed_rows:
        with failed_csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["index", "kind", "url", "error"])
            for row in failed_rows:
                writer.writerow(
                    [
                        as_int(row.get("index"), default=0),
                        str(row.get("kind") or ""),
                        str(row.get("url") or ""),
                        str(row.get("error") or ""),
                    ]
                )
        failed_csv = str(failed_csv_path)
    elif failed_csv_path.exists():
        failed_csv_path.unlink()

    story_title = str(story_settings.get("PageTitle") or lookup_id)
    export_word_result: dict[str, object]
    if export_word:
        try:
            export_word_result = try_export_word(
                session=session,
                sway_url=sway_url,
                lookup_id=lookup_id,
                story_title=story_title,
                common_settings=common_settings,
                story_settings=story_settings,
                exports_dir=exports_dir,
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            export_word_result = {"status": "failed", "file": "", "reason": str(exc)}
    else:
        export_word_result = {"status": "skipped", "file": "", "reason": "disabled_by_flag"}

    log_payload = {
        "source_url": sway_url,
        "lookup_id": lookup_id,
        "folder": str(sway_dir),
        "title": story_settings.get("PageTitle"),
        "word_export": export_word_result,
        "total_candidate_urls": len(all_urls),
        "download_jobs": len(jobs),
        "results": results,
    }
    if failed_csv:
        log_payload["failed_files_csv"] = failed_csv
    log_json.write_text(json.dumps(log_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    ok_count = sum(1 for row in results if row.get("status") == "ok")
    skipped_count = sum(1 for row in results if str(row.get("status", "")).startswith("skipped_"))
    fail_count = len(results) - ok_count - skipped_count

    return {
        "source_url": sway_url,
        "lookup_id": lookup_id,
        "title": story_settings.get("PageTitle"),
        "folder": str(sway_dir),
        "jobs": len(jobs),
        "ok": ok_count,
        "skipped": skipped_count,
        "failed": fail_count,
        "video_candidates": sum(1 for kind, _ in candidates if kind == "video"),
        "word_export": export_word_result,
        "log": str(log_json),
        "failed_csv": failed_csv,
    }


def main() -> int:
    args = parse_args()
    all_urls = normalize_url_inputs(args.urls, args.urls_file)
    if not all_urls:
        raise RuntimeError("No valid URLs found")

    output_root = Path(args.output).expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    index_path = output_root / "download_index.json"
    index = load_global_index(index_path)

    summaries: list[dict[str, object]] = []
    for i, url in enumerate(all_urls, start=1):
        print(f"[{i}/{len(all_urls)}] Processing: {url}")
        try:
            summary = process_one_sway(
                sway_url=url,
                output_root=output_root,
                timeout=args.timeout,
                max_workers=args.max_workers,
                include_unknown=args.include_unknown,
                dedupe_mode=args.dedupe,
                index=index,
                export_word=(not args.skip_export_word),
            )
            summaries.append(summary)
            print(
                "  -> "
                f"{summary['jobs']} jobs, ok={summary['ok']}, skipped={summary['skipped']}, failed={summary['failed']}"
            )
            export_info = summary.get("word_export")
            if isinstance(export_info, dict):
                print(f"  -> Word export: {export_info.get('status')} {export_info.get('reason') or ''}")
            print(f"  -> Log: {summary.get('log')}")
            failed_csv = str(summary.get("failed_csv") or "")
            if failed_csv:
                print(f"  -> Failed CSV: {failed_csv}")
            print(f"  -> Folder: {summary['folder']}")
        except Exception as exc:  # noqa: BLE001
            print(f"  -> ERROR: {exc}")
            summaries.append({"source_url": url, "error": str(exc)})

    save_global_index(index_path, index)

    global_manifest = output_root / "run_summary.json"
    global_manifest.write_text(
        json.dumps(
            {
                "run_at": datetime.now().isoformat(timespec="seconds"),
                "url_count": len(all_urls),
                "summaries": summaries,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    total_ok = sum(as_int(s.get("ok"), default=0) for s in summaries)
    total_skipped = sum(as_int(s.get("skipped"), default=0) for s in summaries)
    total_failed = sum(as_int(s.get("failed"), default=0) for s in summaries)
    print("Done.")
    print(f"Total downloaded: {total_ok}, skipped duplicates: {total_skipped}, failed: {total_failed}")
    print(f"Global index: {index_path}")
    print(f"Run summary: {global_manifest}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        raise
