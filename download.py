"""Download the granules listed in a manifest written by `search.py --json`.

Granules with an OPeNDAP subset URL are fetched as subsets, the rest as full
files. Downloads run one at a time. Needs an Earthdata login, see
create_netrc.py.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import earthaccess
import requests
from earthaccess.exceptions import LoginAttemptFailure, LoginStrategyUnavailable

MANIFEST_SCHEMA = 1
HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
CHUNK_BYTES = 1 << 20
TIMEOUT = (30, 600)
AUTH_HINT = (
    "check the Earthdata login (uv run create_netrc.py) and that the "
    '"NASA GESDISC DATA ARCHIVE" application is approved for the account'
)


class AuthError(Exception):
    """The server refused the login; retrying or moving on will not help."""


class DownloadError(Exception):
    def __init__(self, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class Task:
    name: str
    url: str
    dest: Path
    subset_hash: str | None
    approx_mb: float | None

    @property
    def kind(self) -> str:
        return "subset" if self.subset_hash else "full"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("manifest", help="JSON file written by search.py --json, or - to read it from stdin")
    parser.add_argument("-o", "--output-dir", type=Path, default=Path("data"), help="directory to write into")
    parser.add_argument("--full", action="store_true", help="download the full granule files, ignoring any subset")
    parser.add_argument("--overwrite", action="store_true", help="re-download files that already exist")
    parser.add_argument("--dry-run", action="store_true", help="show what would be downloaded and exit")
    parser.add_argument("--retries", type=int, default=3, help="extra attempts per granule after a failure")
    return parser.parse_args()


def load_manifest(source: str) -> dict[str, object]:
    text = sys.stdin.read() if source == "-" else Path(source).read_text()
    try:
        manifest = json.loads(text)
    except json.JSONDecodeError as err:
        sys.exit(f"manifest is not valid JSON: {err}")
    schema = manifest.get("schema") if isinstance(manifest, dict) else None
    if schema != MANIFEST_SCHEMA:
        sys.exit(f"manifest schema is {schema!r}, expected {MANIFEST_SCHEMA}; regenerate it with search.py --json")
    if not manifest.get("granules"):
        sys.exit("manifest lists no granules")
    return manifest


def format_size(n_bytes: float) -> str:
    return f"{n_bytes / 1e6:.1f} MB" if n_bytes >= 1e6 else f"{n_bytes / 1e3:.1f} kB"


def error_text(body: str) -> str:
    """Readable one-line summary of an error body, which is often an HTML page."""
    text = re.sub(r"(?s)<(script|style|head).*?</\1>", " ", body)
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())
    specific = re.search(r"error message associated with your request was: (.*?\.)(?= [A-Z]|$)", text)
    return specific.group(1) if specific else text[:300]


def subset_filename(name: str, subset_hash: str) -> str:
    path = Path(name)
    return f"{path.stem}.sub-{subset_hash}{path.suffix}"


def plan(manifest: dict[str, object], output_dir: Path, full: bool) -> list[Task]:
    subset = manifest.get("subset") or {}
    tasks = []
    for granule in manifest["granules"]:
        subset_url = None if full else granule.get("opendap_subset")
        if subset_url:
            subset_hash = hashlib.sha256(urlsplit(subset_url).query.encode()).hexdigest()[:8]
            dest = output_dir / subset_filename(granule["name"], subset_hash)
            tasks.append(Task(granule["name"], subset_url, dest, subset_hash, subset.get("approx_uncompressed_mb")))
        elif granule.get("https"):
            url = granule["https"][0]
            dest = output_dir / Path(urlsplit(url).path).name
            tasks.append(Task(granule["name"], url, dest, None, granule.get("size_mb")))
        else:
            sys.exit(f"{granule['name']}: manifest has no download link")
    return tasks


def print_plan(tasks: list[Task], overwrite: bool) -> None:
    pending_mb = 0.0
    for task in tasks:
        skip = task.dest.exists() and not overwrite
        size = "size unknown" if task.approx_mb is None else f"~{task.approx_mb} MB"
        note = "  (exists, skip)" if skip else ""
        print(f"{task.kind:<6} {task.dest}  {size}{note}")
        if not skip:
            pending_mb += task.approx_mb or 0.0
    note = " (subset sizes are uncompressed upper bounds)" if any(t.subset_hash for t in tasks) else ""
    print(f"\n{len(tasks)} granule(s), ~{pending_mb:.1f} MB to download{note}")


def write_manifest_copies(manifest: dict[str, object], tasks: list[Task], output_dir: Path) -> None:
    text = json.dumps(manifest, indent=2) + "\n"
    for subset_hash in sorted({t.subset_hash for t in tasks if t.subset_hash}):
        (output_dir / f"manifest.sub-{subset_hash}.json").write_text(text)


def login() -> requests.Session:
    for strategy in ("environment", "netrc"):
        try:
            auth = earthaccess.login(strategy=strategy)
        except LoginStrategyUnavailable:
            continue
        except LoginAttemptFailure as err:
            sys.exit(f"Earthdata login via {strategy} was rejected: {err}")
        if auth.authenticated:
            return earthaccess.get_requests_https_session()
    sys.exit("no Earthdata credentials found; run: uv run create_netrc.py")


def fetch(session: requests.Session, task: Task) -> int:
    """Stream one file to disk, returning the number of bytes written."""
    part = task.dest.with_name(task.dest.name + ".part")
    try:
        with session.get(task.url, stream=True, timeout=TIMEOUT) as response:
            if response.status_code in (401, 403):
                raise AuthError(f"HTTP {response.status_code} from {urlsplit(response.url).netloc}")
            if response.status_code != 200:
                retryable = response.status_code >= 500 or response.status_code in (408, 429)
                raise DownloadError(f"HTTP {response.status_code}: {error_text(response.text)}", retryable)
            expected = response.headers.get("Content-Length")
            encoded = "Content-Encoding" in response.headers
            written = 0
            head = b""
            with part.open("wb") as out:
                for chunk in response.iter_content(CHUNK_BYTES):
                    if len(head) < len(HDF5_MAGIC):
                        head = (head + chunk)[: len(HDF5_MAGIC)]
                    out.write(chunk)
                    written += len(chunk)
            if head != HDF5_MAGIC:
                if "html" in response.headers.get("Content-Type", "").lower():
                    raise AuthError(f"got an HTML page from {urlsplit(response.url).netloc} instead of data")
                with part.open("rb") as body:
                    text = error_text(body.read(4096).decode(errors="replace"))
                raise DownloadError(f"response is not a NetCDF-4 file: {text}")
            if expected is not None and not encoded and written != int(expected):
                raise DownloadError(f"incomplete: got {written} of {expected} bytes")
        part.replace(task.dest)
        return written
    finally:
        part.unlink(missing_ok=True)


def fetch_with_retries(session: requests.Session, task: Task, retries: int) -> int:
    for attempt in range(retries + 1):
        try:
            return fetch(session, task)
        except (DownloadError, requests.RequestException) as err:
            if attempt == retries or not getattr(err, "retryable", True):
                raise DownloadError(str(err)) from err
            wait = 5 * 2**attempt
            print(f"  attempt {attempt + 1} failed ({err}); retrying in {wait}s", flush=True)
            time.sleep(wait)
    raise AssertionError("unreachable")


def main() -> None:
    args = parse_args()
    manifest = load_manifest(args.manifest)
    tasks = plan(manifest, args.output_dir, args.full)
    if args.dry_run:
        print_plan(tasks, args.overwrite)
        return

    pending = [t for t in tasks if args.overwrite or not t.dest.exists()]
    skipped = len(tasks) - len(pending)
    if not pending:
        print(f"all {len(tasks)} file(s) already in {args.output_dir}; use --overwrite to re-download")
        return

    session = login()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    failures: list[Task] = []
    for i, task in enumerate(pending, 1):
        print(f"[{i}/{len(pending)}] {task.kind} {task.dest.name}", flush=True)
        started = time.monotonic()
        try:
            written = fetch_with_retries(session, task, args.retries)
        except AuthError as err:
            sys.exit(f"  {err}\n{AUTH_HINT}")
        except DownloadError as err:
            print(f"  failed: {err}", flush=True)
            failures.append(task)
            continue
        print(f"  {format_size(written)} in {time.monotonic() - started:.0f}s", flush=True)

    done = len(pending) - len(failures)
    if done:
        write_manifest_copies(manifest, [t for t in pending if t.dest.exists()], args.output_dir)
    print(f"\n{done} downloaded, {skipped} skipped, {len(failures)} failed -> {args.output_dir}", flush=True)
    if failures:
        sys.exit("failed: " + ", ".join(task.name for task in failures))


if __name__ == "__main__":
    main()
