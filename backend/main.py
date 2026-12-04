from __future__ import annotations

import http.client
import ipaddress
import logging
import math
import os
import re
import shutil
import socket
import ssl
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
CHUNK_SIZE = 256 * 1024
MAX_CONNECTIONS = 8
MAX_PARALLEL_PARTS = 4
MAX_ACTIVE_JOBS = 4
MAX_REDIRECTS = 5
# Socket timeout is an inactivity limit (connect/read), not a total download limit.
# Give slower public hosts more time before treating a stalled connection as failed.
REQUEST_TIMEOUT = 120

app = FastAPI(title="Multithreaded File Downloader")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
logger = logging.getLogger("downloader")

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_network_slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
_job_executor = ThreadPoolExecutor(max_workers=MAX_ACTIVE_JOBS)


class DownloadRequest(BaseModel):
    url: str


class PinnedHTTPConnection(http.client.HTTPConnection):
    """Connect to an already-checked address while retaining the URL host header."""

    def __init__(self, host: str, port: int, pinned_ip: str):
        super().__init__(host, port, timeout=REQUEST_TIMEOUT)
        self.pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self.pinned_ip, self.port), self.timeout, self.source_address
        )


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """TLS connects to a checked IP but verifies the certificate for the URL host."""

    def __init__(self, host: str, port: int, pinned_ip: str):
        super().__init__(host, port, timeout=REQUEST_TIMEOUT)
        self.pinned_ip = pinned_ip

    def connect(self) -> None:
        raw_socket = socket.create_connection(
            (self.pinned_ip, self.port), self.timeout, self.source_address
        )
        self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)


def validate_and_resolve(url: str) -> tuple[str, list[str]]:
    """Accept public HTTP(S) URLs and return their checked public IP addresses."""
    if not isinstance(url, str) or not url or len(url) > 4096:
        raise ValueError("Enter a valid HTTP or HTTPS URL.")

    try:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("The URL is malformed.") from exc

    if scheme not in {"http", "https"}:
        raise ValueError("Only HTTP and HTTPS links are allowed.")
    if not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("The URL must have a host and must not contain login details.")
    if any(ch.isspace() for ch in url) or "\\" in url:
        raise ValueError("The URL contains invalid characters.")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("The URL contains an invalid port.")

    host = host.rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("The URL contains an invalid server name.") from exc
    if not host or host == "localhost" or host.endswith(".localhost"):
        raise ValueError("Local addresses are not allowed.")
    if host.endswith((".local", ".lan", ".internal", ".home", ".test", ".invalid")):
        raise ValueError("Local network addresses are not allowed.")

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        addresses = [str(literal_ip)]
    else:
        # A bare single-label hostname is generally a machine on the local network.
        if "." not in host:
            raise ValueError("Local network addresses are not allowed.")
        try:
            records = socket.getaddrinfo(host, port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(record[4][0] for record in records))
        except OSError as exc:
            raise RuntimeError("The server name could not be resolved.") from exc

    if not addresses:
        raise RuntimeError("The server name did not resolve to an address.")
    for address in addresses:
        try:
            resolved_ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise ValueError("The server resolved to an invalid address.") from exc
        if not resolved_ip.is_global:
            raise ValueError("Private or local network addresses are not allowed.")

    return host, addresses


def _request_target(parsed) -> str:
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    return target


def open_checked_response(url: str, headers: dict[str, str]):
    """GET a URL, checking every redirect and pinning each connection to its IP."""
    current_url = url
    for _ in range(MAX_REDIRECTS + 1):
        host, addresses = validate_and_resolve(current_url)
        parsed = urlsplit(current_url)
        scheme = parsed.scheme.lower()
        port = parsed.port or (443 if scheme == "https" else 80)
        connection_type = PinnedHTTPSConnection if scheme == "https" else PinnedHTTPConnection
        connection = connection_type(host, port, addresses[0])
        try:
            connection.request("GET", _request_target(parsed), headers=headers)
            response = connection.getresponse()
        except Exception:
            connection.close()
            raise

        if response.status in {301, 302, 303, 307, 308}:
            location = response.getheader("Location")
            response.close()
            connection.close()
            if not location:
                raise RuntimeError("The server returned a redirect without a destination.")
            current_url = urljoin(current_url, location)
            continue

        return connection, response, current_url

    raise RuntimeError("The server redirected too many times.")


def _safe_filename(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or "download"
    name = name.replace("\\", "_").replace("/", "_").replace("\x00", "_").strip(" .")
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name)
    return name[:180] or "download"


def _set_stage(job_id: str, stage: str, **values) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job["stage"] = stage
            job.update(values)


def _set_part_state(job_id: str, part_index: int, state: str) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None and part_index < len(job["parts"]):
            job["parts"][part_index]["state"] = state


def _add_progress(job_id: str, amount: int, part_index: int | None = None) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job["downloaded"] += amount
            if job["transfer_started_at"] is None:
                job["transfer_started_at"] = time.monotonic()
            if part_index is not None and part_index < len(job["parts"]):
                job["parts"][part_index]["downloaded"] += amount


def _add_assembly_progress(job_id: str, amount: int) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job["assembly_downloaded"] += amount


def _download_single(url: str, destination: Path, job_id: str, initial=None) -> tuple[int, str]:
    connection = response = None
    try:
        if initial is None:
            _network_slots.acquire()
            connection, response, final_url = open_checked_response(
                url, {"Accept-Encoding": "identity", "User-Agent": "LearningDownloader/1.0"}
            )
        else:
            connection, response, final_url = initial

        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"The file server returned HTTP {response.status}.")
        total_header = response.getheader("Content-Length")
        total = int(total_header) if total_header and total_header.isdigit() else None
        _set_stage(
            job_id,
            "downloading",
            strategy="single",
            supports_ranges=False,
            connections=1,
            total=total,
            filename=_safe_filename(final_url),
            parts=[{"number": 1, "label": "Single connection", "start": None,
                    "end": None, "downloaded": 0, "total": total, "state": "downloading"}],
        )
        written = 0
        with destination.open("wb") as output:
            while True:
                block = response.read(CHUNK_SIZE)
                if not block:
                    break
                output.write(block)
                written += len(block)
                _add_progress(job_id, len(block), part_index=0)
        if total is not None and written != total:
            raise RuntimeError("The connection ended before the complete file arrived.")
        _set_part_state(job_id, 0, "complete")
        return written, final_url
    finally:
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()
        _network_slots.release()


def _download_part(url: str, start: int, end: int, total: int, destination: Path,
                   job_id: str, validator: str | None, part_index: int) -> None:
    _network_slots.acquire()
    connection = response = None
    expected = end - start + 1
    _set_part_state(job_id, part_index, "connecting")
    try:
        headers = {
            "Range": f"bytes={start}-{end}",
            "Accept-Encoding": "identity",
            "User-Agent": "LearningDownloader/1.0",
        }
        if validator:
            headers["If-Range"] = validator
        connection, response, _ = open_checked_response(url, headers)
        expected_range = f"bytes {start}-{end}/{total}"
        actual_range = (response.getheader("Content-Range") or "").strip()
        if response.status != 206 or actual_range != expected_range:
            raise RuntimeError("The server did not return the requested byte range.")
        length_header = response.getheader("Content-Length")
        if length_header and (not length_header.isdigit() or int(length_header) != expected):
            raise RuntimeError("The server returned an invalid range length.")

        _set_part_state(job_id, part_index, "downloading")
        written = 0
        with destination.open("wb") as output:
            while True:
                block = response.read(CHUNK_SIZE)
                if not block:
                    break
                written += len(block)
                if written > expected:
                    raise RuntimeError("The server sent more bytes than the requested range.")
                output.write(block)
                _add_progress(job_id, len(block), part_index=part_index)
        if written != expected:
            raise RuntimeError("A download part ended before all its bytes arrived.")
        _set_part_state(job_id, part_index, "complete")
    except Exception:
        _set_part_state(job_id, part_index, "failed")
        raise
    finally:
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()
        _network_slots.release()


def _probe_and_download(url: str, directory: Path, job_id: str) -> Path:
    _network_slots.acquire()
    connection = response = None
    initial = None
    slot_transferred = False
    try:
        connection, response, final_url = open_checked_response(
            url,
            {"Range": "bytes=0-0", "Accept-Encoding": "identity", "User-Agent": "LearningDownloader/1.0"},
        )
        if response.status == 200:
            # A server that ignores Range has already started the ordinary download.
            initial = (connection, response, final_url)
            connection = response = None
            slot_transferred = True
        elif response.status == 206:
            match = re.fullmatch(r"bytes\s+0-0/(\d+)", (response.getheader("Content-Range") or "").strip(), re.I)
            if match and int(match.group(1)) > 0:
                total = int(match.group(1))
                etag = response.getheader("ETag")
                modified = response.getheader("Last-Modified")
                validator = etag if etag and not etag.lstrip().startswith("W/") else modified
                parts_count = min(MAX_PARALLEL_PARTS, total)
                part_size = math.ceil(total / parts_count)
                part_paths = []
                parts = []
                for index in range(parts_count):
                    start = index * part_size
                    end = min(total - 1, start + part_size - 1)
                    parts.append({
                        "number": index + 1,
                        "label": f"Part {index + 1}",
                        "start": start,
                        "end": end,
                        "downloaded": 0,
                        "total": end - start + 1,
                        "state": "queued",
                    })
                _set_stage(
                    job_id,
                    "downloading",
                    strategy="parallel",
                    supports_ranges=True,
                    connections=parts_count,
                    total=total,
                    filename=_safe_filename(final_url),
                    parts=parts,
                )
                response.close()
                connection.close()
                response = connection = None
                with ThreadPoolExecutor(max_workers=parts_count) as executor:
                    futures = []
                    for index in range(parts_count):
                        start = parts[index]["start"]
                        end = parts[index]["end"]
                        part_path = directory / f"part-{index}.tmp"
                        part_paths.append(part_path)
                        futures.append(executor.submit(
                            _download_part, final_url, start, end, total, part_path,
                            job_id, validator, index
                        ))
                    for future in futures:
                        future.result()

                assembled = directory / "complete.tmp"
                _set_stage(job_id, "assembling", assembly_downloaded=0, assembly_total=total)
                with assembled.open("wb") as output:
                    for part_path in part_paths:
                        with part_path.open("rb") as part:
                            while True:
                                block = part.read(CHUNK_SIZE)
                                if not block:
                                    break
                                output.write(block)
                                _add_assembly_progress(job_id, len(block))
                if assembled.stat().st_size != total:
                    raise RuntimeError("The assembled file size did not match the server's file size.")
                for part_path in part_paths:
                    part_path.unlink(missing_ok=True)
                return assembled

        # A server may reject Range or return an unusable range response; use one GET.
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()
        response = connection = None
        return_path = directory / "complete.tmp"
    finally:
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()
        if not slot_transferred:
            _network_slots.release()

    _download_single(url, return_path, job_id, initial=initial)
    return return_path


def _run_job(job_id: str, url: str) -> None:
    directory = Path(tempfile.mkdtemp(prefix="downloader-"))
    try:
        destination = _probe_and_download(url, directory, job_id)
        with _jobs_lock:
            job = _jobs[job_id]
            job["path"] = str(destination)
            job["state"] = "complete"
            job["stage"] = "ready"
            job["finished_at"] = time.monotonic()
    except Exception as exc:
        logger.exception("Download job %s failed (%s)", job_id, type(exc).__name__)
        shutil.rmtree(directory, ignore_errors=True)
        if isinstance(exc, ssl.SSLCertVerificationError):
            message = "The server's security certificate could not be verified."
        elif isinstance(exc, (socket.timeout, TimeoutError)):
            message = "The server took too long to respond. Try again."
        elif isinstance(exc, socket.gaierror):
            message = "The server name could not be resolved. Check the URL."
        elif isinstance(exc, (ConnectionError, http.client.RemoteDisconnected)):
            message = "The connection was interrupted. Check the link and try again."
        elif isinstance(exc, http.client.HTTPException):
            message = "The server returned an invalid HTTP response."
        elif isinstance(exc, PermissionError):
            message = "The downloader could not write its temporary file. Check disk permissions."
        elif isinstance(exc, OSError):
            message = "The server is unavailable or the download was interrupted. Check the server terminal for details."
        else:
            # RuntimeError messages are raised by this app for specific HTTP/range failures.
            message = str(exc) or "The download failed. Check the server terminal for details."
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job is not None:
                job["state"] = "failed"
                job["error"] = message
                job["finished_at"] = time.monotonic()


def _cleanup_job(job_id: str) -> None:
    with _jobs_lock:
        job = _jobs.pop(job_id, None)
    if job and job.get("path"):
        shutil.rmtree(Path(job["path"]).parent, ignore_errors=True)


def _public_job(job_id: str) -> dict:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Download job not found.")
        total = job["total"]
        downloaded = job["downloaded"]
        now = time.monotonic()
        started_at = job["started_at"]
        elapsed_seconds = max(0.0, (job["finished_at"] or now) - started_at)
        transfer_started_at = job["transfer_started_at"]
        transfer_seconds = (
            max(0.0, (job["finished_at"] or now) - transfer_started_at)
            if transfer_started_at is not None else 0.0
        )
        speed = downloaded / transfer_seconds if transfer_seconds > 0 else 0.0
        return {
            "state": job["state"],
            "stage": job["stage"],
            "strategy": job["strategy"],
            "supports_ranges": job["supports_ranges"],
            "connections": job["connections"],
            "downloaded": downloaded,
            "total": total,
            "progress": min(100, int(downloaded * 100 / total)) if total else None,
            "parts": [dict(part) for part in job["parts"]],
            "assembly_downloaded": job["assembly_downloaded"],
            "assembly_total": job["assembly_total"],
            "elapsed_seconds": round(elapsed_seconds, 1),
            "transfer_seconds": round(transfer_seconds, 1),
            "speed_bytes_per_second": round(speed),
            "error": job["error"],
        }


@app.get("/")
def home():
    return FileResponse(STATIC_DIR / "index.html")


@app.post("/api/downloads", status_code=202)
def start_download(request: DownloadRequest):
    try:
        validate_and_resolve(request.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    with _jobs_lock:
        active = sum(job["state"] in {"queued", "running"} for job in _jobs.values())
        if active >= MAX_ACTIVE_JOBS:
            raise HTTPException(status_code=429, detail="The downloader is busy. Try again shortly.")
        job_id = os.urandom(16).hex()
        _jobs[job_id] = {
            "state": "running",
            "stage": "checking_ranges",
            "strategy": None,
            "supports_ranges": None,
            "connections": 0,
            "downloaded": 0,
            "total": None,
            "parts": [],
            "assembly_downloaded": 0,
            "assembly_total": None,
            "started_at": time.monotonic(),
            "transfer_started_at": None,
            "finished_at": None,
            "filename": "download",
            "path": None,
            "error": None,
        }
    _job_executor.submit(_run_job, job_id, request.url)
    return {"id": job_id}


@app.get("/api/downloads/{job_id}")
def download_status(job_id: str):
    return _public_job(job_id)


@app.get("/api/downloads/{job_id}/file")
def get_download(job_id: str):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Download job not found.")
        if job["state"] != "complete" or not job.get("path"):
            raise HTTPException(status_code=409, detail="The file is not ready yet.")
        file_path = job["path"]
        filename = job["filename"]
    return FileResponse(
        file_path,
        filename=filename,
        media_type="application/octet-stream",
        background=BackgroundTask(_cleanup_job, job_id),
    )
