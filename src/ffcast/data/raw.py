"""Raw download store: bytes saved unmodified under data/raw/<source>/<download-date>/ with a
SHA-256 manifest. Nothing in the project reads a remote endpoint except through `fetch`."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

import requests

DATA_ROOT = Path(__file__).resolve().parents[3] / "data"
REPO_ROOT = DATA_ROOT.parent
RAW_ROOT = DATA_ROOT / "raw"
RETRY_WAITS = (10, 40)  # seconds before the second and third attempt of a download
USER_AGENT = "foundation-forecast-research/0.1 (public-data research client)"


def _scrub_local_paths(text: str) -> str:
    """Replace repo and home directory prefixes so local usernames/paths do not enter manifests."""
    out = text
    for prefix, token in ((REPO_ROOT, "<repo>"), (Path.home(), "~")):
        s = str(prefix)
        if s:
            for variant in (s, s.replace("\\", "/")):
                out = re.sub(re.escape(variant), token, out, flags=re.IGNORECASE)
    return out


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class RawFile:
    source: str
    download_date: dt.date
    name: str
    path: Path
    sha256: str
    url: str | None
    fetched_at_utc: str
    http_status: int | None


class RawStore:
    """One directory per (source, download date); a manifest.json lists every file."""

    def __init__(
        self,
        root: Path = RAW_ROOT,
        today: dt.date | None = None,
        *,
        max_timeout: int | None = None,
    ) -> None:
        self.root = Path(root)
        self.today = today or dt.datetime.now(dt.UTC).date()
        self.max_timeout = max_timeout
        self.failures: list[str] = []  # required downloads that failed or were quarantined
        self.diagnostic_failures: list[str] = []  # diagnostic downloads that failed/quarantined
        self.required_ok: set[tuple[str, str]] = set()
        self.required_failed: set[tuple[str, str]] = set()
        self._failed_msgs: dict[tuple[str, str], str] = {}
        self._req_msgs: dict[tuple[str, str], str] = {}
        self._diag_msgs: dict[tuple[str, str], str] = {}

    def _record_failure(self, key: tuple[str, str], msg: str, *, required: bool) -> None:
        self._failed_msgs[key] = msg
        if required or key in self.required_ok or key in self.required_failed:
            self.required_ok.discard(key)
            self.required_failed.add(key)
            if key in self._diag_msgs:
                old_diag = self._diag_msgs.pop(key)
                if old_diag in self.diagnostic_failures:
                    self.diagnostic_failures.remove(old_diag)
            if key not in self._req_msgs:
                self._req_msgs[key] = msg
                self.failures.append(msg)
            else:
                old_req = self._req_msgs[key]
                self._req_msgs[key] = msg
                if old_req in self.failures:
                    self.failures[self.failures.index(old_req)] = msg
        else:
            if key not in self._diag_msgs:
                self._diag_msgs[key] = msg
                self.diagnostic_failures.append(msg)
            else:
                old_diag = self._diag_msgs[key]
                self._diag_msgs[key] = msg
                if old_diag in self.diagnostic_failures:
                    self.diagnostic_failures[self.diagnostic_failures.index(old_diag)] = msg

    def dir_for(self, source: str, day: dt.date | None = None) -> Path:
        d = self.root / source / (day or self.today).isoformat()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def manifest_path(self, source: str, day: dt.date | None = None) -> Path:
        return self.dir_for(source, day) / "manifest.json"

    def _load_manifest(self, source: str, day: dt.date | None = None) -> dict:
        p = self.manifest_path(source, day)
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
        return {"source": source, "download_date": (day or self.today).isoformat(), "files": {}}

    def _save_manifest(self, source: str, m: dict, day: dt.date | None = None) -> None:
        self.manifest_path(source, day).write_text(
            json.dumps(m, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def put(
        self,
        source: str,
        name: str,
        content: bytes,
        url: str | None = None,
        http_status: int | None = None,
        extra: dict | None = None,
    ) -> RawFile:
        d = self.dir_for(source)
        path = d / name
        path.write_bytes(content)
        digest = sha256_bytes(content)
        fetched = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        m = self._load_manifest(source)
        m["files"][name] = {
            "sha256": digest,
            "bytes": len(content),
            "url": url,
            "fetched_at_utc": fetched,
            "http_status": http_status,
            **(extra or {}),
        }
        self._save_manifest(source, m)
        return RawFile(source, self.today, name, path, digest, url, fetched, http_status)

    def fetch(
        self,
        source: str,
        name: str,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        timeout: int = 300,
        reuse: bool = True,
        required: bool = True,
    ) -> RawFile:
        """GET `url` and store the body unmodified. If the same name exists for today and
        `reuse`, return the stored file without a network call (idempotent daily runs).
        Non-200 responses are stored too (with suffix .error) and raise. Network errors and
        HTTP 429/5xx are retried (three attempts, waiting 10 and 40 seconds); a download that
        still fails raises DownloadError and is listed in `self.failures` (when `required`) or
        `self.diagnostic_failures` (when not `required`)."""
        key = (source, name)
        if reuse and key in self._failed_msgs:
            msg = self._failed_msgs[key]
            if required:
                self._record_failure(key, msg, required=True)
            raise DownloadError(msg)
        d = self.dir_for(source)
        if reuse and (d / name).exists():
            m = self._load_manifest(source)["files"].get(name)
            if m and m.get("http_status") == 200 and not m.get("quarantined"):
                if required:
                    self.required_ok.add(key)
                    self.required_failed.discard(key)
                return RawFile(
                    source,
                    self.today,
                    name,
                    d / name,
                    m["sha256"],
                    m.get("url"),
                    m["fetched_at_utc"],
                    200,
                )
        h = {"User-Agent": USER_AGENT, **(headers or {})}
        eff_timeout = min(timeout, self.max_timeout) if self.max_timeout is not None else timeout
        waits = RETRY_WAITS
        for attempt in range(len(waits) + 1):
            last = attempt == len(waits)
            try:
                resp = requests.get(url, params=params, headers=h, timeout=eff_timeout)
            except requests.RequestException as e:
                if not last:
                    time.sleep(waits[attempt])
                    continue
                msg = f"{source}/{name}: {type(e).__name__} from {url} after {attempt + 1} attempts"
                self._record_failure(key, msg, required=required)
                raise DownloadError(msg) from e
            full_url = resp.url
            if resp.status_code == 200:
                rf = self.put(source, name, resp.content, full_url, 200)
                self._failed_msgs.pop(key, None)
                if required:
                    self.required_ok.add(key)
                    self.required_failed.discard(key)
                return rf
            if (resp.status_code == 429 or resp.status_code >= 500) and not last:
                time.sleep(waits[attempt])
                continue
            self.put(source, name + ".error", resp.content, full_url, resp.status_code)
            msg = f"{source}/{name}: HTTP {resp.status_code} from {full_url}"
            self._record_failure(key, msg, required=required)
            raise DownloadError(msg)
        raise AssertionError("unreachable")

    def quarantine(self, rf: RawFile, reason: str, *, required: bool = True) -> str:
        """Move an unparseable or empty HTTP 200 file to `<name>.quarantine.<sha12>` so bytes
        remain on disk, manifest verification passes, and subsequent retries re-fetch."""
        qname = f"{rf.name}.quarantine.{rf.sha256[:12]}"
        qpath = rf.path.parent / qname
        if rf.path.exists():
            os.replace(rf.path, qpath)
        m = self._load_manifest(rf.source, rf.download_date)
        meta = m["files"].pop(rf.name, None)
        existing_q = m["files"].get(qname)
        base_meta = (
            meta
            or existing_q
            or {
                "sha256": rf.sha256,
                "bytes": qpath.stat().st_size if qpath.exists() else 0,
                "url": rf.url,
                "fetched_at_utc": rf.fetched_at_utc,
                "http_status": rf.http_status,
            }
        )
        clean_reason = _scrub_local_paths(reason)
        m["files"][qname] = {**base_meta, "quarantined": clean_reason}
        self._save_manifest(rf.source, m, rf.download_date)
        msg = f"{rf.source}/{rf.name}: quarantined ({clean_reason})"
        self._record_failure((rf.source, rf.name), msg, required=required)
        return msg

    def register_manual(self, source: str, path: Path, note: str) -> RawFile:
        """Hash and record a file the owner downloaded by hand (e.g. a StatCan zip fetched in a
        browser). The file is copied into the store; provenance is `manual`."""
        content = Path(path).read_bytes()
        return self.put(f"{source}-manual", Path(path).name, content, None, None, {"note": note})

    def list_days(self, source: str) -> list[dt.date]:
        d = self.root / source
        if not d.exists():
            return []
        return sorted(dt.date.fromisoformat(p.name) for p in d.iterdir() if p.is_dir())

    def verify(self, source: str, day: dt.date) -> list[str]:
        """Return names whose bytes no longer match the manifest."""
        m = self._load_manifest(source, day)
        bad = []
        for name, meta in m["files"].items():
            p = self.dir_for(source, day) / name
            if not p.exists() or sha256_file(p) != meta["sha256"]:
                bad.append(name)
        return bad


class DownloadError(RuntimeError):
    pass
