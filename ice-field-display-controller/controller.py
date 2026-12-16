#!/usr/bin/env python3
"""Local controller and display pages for Ice & Field display nodes."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import html
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

APP_NAME = "Ice & Field Display Controller"
VERSION = "0.1.0-dev"
FAVICON_DATA_URI = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAADiklEQVRYw+2WXWgUVxTHf7Mzu9nPZDcmatZsQpJqmxhtkUIsakvbgEmeWpBSoZbqk1BSKJU8FEHEt6XWBl9qKYqID31SQUiblrYoFFpJsGltoquYhA2TmElddT8yOzszPszqZrsbXbOBPpgD9+Xe8/G/5/zvuQeedxHo7gsAbYBY5FxmIBzJt7BB14H1QF2ZsQ1gTAK2AN8BriJKJ4HevB2pAuATYF+ZAFTgIyl7cxfgLqLkWMTYsYj+s4gISLb/mwMrAKQnH5uCeWhLJbAOqMkSJ+q4YkiaWRS7CdzJ6pVCwuSiAKpFjf2rox3AeaAVqAQ0QD7dfM13bLqBoUQlBsJ/nfYCf5QAwASUogCaK5IcbYjQU6VstvhqB9MEIwNQ9X71DNt9MY5MNXFaCZLOZcMAZhgITyy5BGsklf6GG/T4FWyiBK1vQctW0DW4NgjjwwiCScihEg7dRDVsnJmrw8zPxNI4IGDyYY1Ml1/BJgD17bC5G349AW4/vPYBKOMQnwPAL2XoC05wOR7gtuqyXMAquvuCJaQ/xkA4lQdgrT3NnhoZ6dFl/EFI/AvydXD5rDI43MDcY5uXnAneCdzh2HQjgBPoB1JPAZABPgUG8wC0u+K0OBfYRv+CjZ3Q3AHr2kC5Dfdn8tuZANu8MY4LITKmTQBCJWReA7wFfaCxYh6XYOQ25h9A6j68exg8Abh8CvSMxQl/Lsu1dg2HYJbfiIyFPpw+ePtjq96/nYFAPfhqYe0G6NidLeOCii5HI7qlukkYIl5Rh9DLFvG+/9J6AboGnb2QScPozxCTH9tNaw7ShlB+BkZTHm7MZz85pxe0edDT1vsfPgeJOajfCNPXc2wy4dKDAJmcKxVIlrD0ggzMZuycUupod8VxTP4Jm7rg1V1WwNom8FTD3z/Cjr0w+BXEZEaSPi7EahcGPwCMlDKMFAAwETir1LHde49dgow42A+bdlrNSE3AT8fh7hS074RgG9HZGAejLUTTFY9c6MAIA+FLS+6Ed3U7n02uJ2GIvGdM4lW+LoR/9SKjKQ+fRzfww71V2f6zjL/hlOakd+JFfo9XDp1oGrsJvJKdmkxg6tvZ4Oov5MYXIqq7rOBPnAeShsg3s/VDwB7gTeB14A2gZ/946y8R1VN28BLmARAOD2tA7s3ZXdDZabJMsjKSrQCQgH+yc1wxQo4V7OhpgLPA0CL/fIQVeQZ5CP3DL7yfnCjEAAAAAElFTkSuQmCC"
OUTPUT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
KINDS = {"standby", "web", "image", "video", "slideshow"}
CHANNELS = {
    "schedule": "Schedule",
    "pricing": "Pricing",
    "rules": "Public Skating Rules",
    "video_for_screens": "Video for Screens",
}
MEDIA_ID_RE = re.compile(r"^[a-f0-9]{32}$")
FLEET_NODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
MEDIA_TYPES = {
    ".mp4": ("video", "video/mp4"),
    ".webm": ("video", "video/webm"),
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".svg": ("image", "image/svg+xml"),
}
MAX_UPLOAD_BYTES = 8 * 1024 * 1024 * 1024
STORAGE_RESERVE_BYTES = 1024 * 1024 * 1024
FLEET_NODES_LOCK = threading.RLock()
MEDIA_PUSH_DELAY_SECONDS = 300
MASTER_FEED_URL = "http://100.112.216.40:8788/api/sync/manifest"
CLOUD_API_BASE = "https://shows.iceandfield.com/wp-json/ice-field-display-cloud/v1"
SYNC_DEFAULTS = {
    "mode": "node",
    "interval_seconds": 300,
    "primary_manifest_url": MASTER_FEED_URL,
    "cloud_manifest_url": f"{CLOUD_API_BASE}/manifest",
    "cloud_api_base": CLOUD_API_BASE,
    "cloud_username": "",
    "cloud_application_password": "",
}


class FileLock:
    """Reentrant lock shared by threads in this process and by other processes.

    The controller, fleet sync service, and personalization helper are separate
    programs that read-modify-write the same JSON files, so a thread lock alone
    cannot stop one of them from saving over another's change.
    """

    def __init__(self, path: Path):
        self.path = path
        self._thread_lock = threading.RLock()
        self._depth = 0
        self._handle = None

    def __enter__(self) -> "FileLock":
        self._thread_lock.acquire()
        if self._depth == 0:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._handle = self.path.open("a")
                fcntl.flock(self._handle, fcntl.LOCK_EX)
            except BaseException:
                if self._handle is not None:
                    self._handle.close()
                    self._handle = None
                self._thread_lock.release()
                raise
        self._depth += 1
        return self

    def __exit__(self, *_exc: object) -> None:
        self._depth -= 1
        if self._depth == 0 and self._handle is not None:
            fcntl.flock(self._handle, fcntl.LOCK_UN)
            self._handle.close()
            self._handle = None
        self._thread_lock.release()


def write_json_atomic(path: Path, value: object, *, indent: int | None = None, mode: int | None = None, durable: bool = False) -> None:
    """Replace a JSON file in one step so readers never see a partial write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if indent is None:
                json.dump(value, handle, separators=(",", ":"), sort_keys=True)
            else:
                json.dump(value, handle, indent=indent, sort_keys=True)
            handle.write("\n")
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def screen_summaries(state: dict) -> list[dict]:
    """Describe this device's screens for fleet status and master check-ins."""
    takeovers = state.get("takeovers", {}) if isinstance(state.get("takeovers"), dict) else {}
    return [
        {"output": str(output), "name": str(assignment.get("label", output)),
         "channel": str(assignment.get("channel", "")), "kind": str(assignment.get("kind", "standby")),
         "takeover": dict(takeovers.get(output, {}))}
        for output, assignment in state.get("assignments", {}).items()
        if isinstance(assignment, dict)
    ]


def state_directory() -> Path:
    configured = os.environ.get("IFDC_STATE_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".local/share/ice-field-display-controller"


def fleet_nodes_path() -> Path:
    return state_directory() / "fleet-nodes.json"


def load_fleet_nodes(path: Path | None = None) -> list[dict]:
    target = path or fleet_nodes_path()
    with FLEET_NODES_LOCK:
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {"nodes": {}}
        nodes = payload.get("nodes", {}) if isinstance(payload, dict) else {}
        if not isinstance(nodes, dict):
            return []
        return sorted(
            (dict(item) for item in nodes.values() if isinstance(item, dict)),
            key=lambda item: str(item.get("hostname", "")),
        )


def record_fleet_node(payload: dict, address: str, path: Path | None = None) -> dict:
    hostname = str(payload.get("hostname", "")).strip()
    if not FLEET_NODE_RE.fullmatch(hostname):
        raise ValueError("Invalid display node hostname.")
    revision = max(0, int(payload.get("revision", 0)))
    screens = []
    for item in payload.get("screens", []) if isinstance(payload.get("screens", []), list) else []:
        if not isinstance(item, dict):
            continue
        output = str(item.get("output", "")).strip()[:64]
        name = str(item.get("name", "")).strip()[:80]
        if output and name:
            channel = str(item.get("channel", "")).strip()
            kind = str(item.get("kind", "standby")).strip()
            screens.append({
                "output": output,
                "name": name,
                "channel": channel if channel in CHANNELS else "",
                "kind": kind if kind in KINDS else "standby",
                "takeover": {
                    "kind": str(item.get("takeover", {}).get("kind", "")),
                    "source": str(item.get("takeover", {}).get("source", ""))[:32_768],
                    "start_at": int(item.get("takeover", {}).get("start_at", 0)),
                    "end_at": int(item.get("takeover", {}).get("end_at", 0)),
                } if isinstance(item.get("takeover"), dict) else {},
            })
        if len(screens) >= 8:
            break
    target = path or fleet_nodes_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with FLEET_NODES_LOCK:
        try:
            saved = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            saved = {"schema": 1, "nodes": {}}
        nodes = saved.setdefault("nodes", {})
        if not isinstance(nodes, dict):
            nodes = saved["nodes"] = {}
        node = {
            "hostname": hostname,
            "address": str(address),
            "revision": revision,
            "last_updated": int(time.time()),
            "role": "node",
            "screens": screens,
        }
        nodes[hostname] = node
        write_json_atomic(target, saved)
    return node


def master_fleet_node(store: "StateStore", primary_url: str = "") -> dict:
    state = store.load()
    if not primary_url:
        primary_url = str(load_sync_config().get("primary_manifest_url", ""))
    try:
        updated = int(store.path.stat().st_mtime)
    except OSError:
        updated = int(time.time())
    return {
        "hostname": socket.gethostname(),
        "address": urlparse(primary_url).hostname or "This device",
        "revision": int(state.get("revision", 0)),
        "last_updated": updated,
        "role": "master",
        "screens": screen_summaries(state),
    }


def local_fleet_node(store: "StateStore", config: dict | None = None) -> dict:
    """Describe this device accurately when its controller UI runs in node mode."""
    state = store.load()
    config = config or load_sync_config()
    last_sync = state.get("last_sync", {}) if isinstance(state.get("last_sync"), dict) else {}
    try:
        updated = int(last_sync.get("at") or store.path.stat().st_mtime)
    except OSError:
        updated = int(time.time())
    return {
        "hostname": socket.gethostname(),
        "address": "This device",
        "revision": int(last_sync.get("revision", state.get("revision", 0))),
        "last_updated": updated,
        "role": "node",
        "master_address": urlparse(str(config.get("primary_manifest_url", ""))).hostname or "Display 01",
        "screens": screen_summaries(state),
    }


def master_fleet_nodes(config: dict, timeout: int = 4) -> list[dict]:
    """Read the master's fleet view for display on a playback node."""
    parsed = urlparse(str(config.get("primary_manifest_url", "")))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("The master manifest address is not configured.")
    url = f"{parsed.scheme}://{parsed.netloc}/api/sync/nodes"
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "IceFieldDisplay/0.1"})
    with urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    nodes = payload.get("nodes", []) if isinstance(payload, dict) else []
    if not isinstance(nodes, list):
        raise ValueError("The master returned an invalid fleet list.")
    return [node for node in nodes if isinstance(node, dict)]


def request_node_sync(nodes: list[dict], timeout: int = 5) -> list[dict]:
    """Ask attached playback nodes to run their normal verified pull immediately."""
    results = []
    for node in nodes:
        if node.get("role") != "node":
            continue
        hostname = str(node.get("hostname", "Playback node"))
        address = str(node.get("address", ""))
        try:
            ip = ipaddress.ip_address(address)
            if ip not in ipaddress.ip_network("100.64.0.0/10"):
                raise ValueError("not a private Tailscale address")
            request = Request(
                f"http://{address}:8788/api/sync/now",
                data=b"{}",
                method="POST",
                headers={"Content-Type": "application/json", "User-Agent": "IceFieldDisplay/0.1"},
            )
            with urlopen(request, timeout=timeout) as response:
                if response.status not in (200, 202):
                    raise OSError(f"HTTP {response.status}")
            results.append({"hostname": hostname, "ok": True})
        except (OSError, ValueError) as error:
            results.append({"hostname": hostname, "ok": False, "error": str(error)})
    return results


class FleetPushQueue:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()

    def deadline(self) -> float:
        try:
            return float(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return 0

    def schedule(self) -> float:
        with self.lock:
            deadline = time.time() + MEDIA_PUSH_DELAY_SECONDS
            staged = self.path.with_suffix(".tmp")
            staged.write_text(str(deadline), encoding="utf-8")
            staged.replace(self.path)
            return deadline

    def cancel(self) -> None:
        with self.lock:
            self.path.unlink(missing_ok=True)

    def claim_due(self, now: float) -> bool:
        with self.lock:
            deadline = self.deadline()
            if not deadline or now < deadline:
                return False
            self.path.unlink(missing_ok=True)
            return True

    def run(self) -> None:
        while True:
            time.sleep(5)
            try:
                if load_sync_config().get("mode") != "controller" or not self.claim_due(time.time()):
                    continue
                results = request_node_sync(load_fleet_nodes())
                successful = sum(item["ok"] for item in results)
                print(f"Scheduled media update requested on {successful}/{len(results)} playback nodes.", flush=True)
            except OSError as error:
                print(f"Scheduled media push warning: {error}", flush=True)


def fleet_node(hostname: str) -> dict | None:
    return next((node for node in load_fleet_nodes() if node.get("hostname") == hostname), None)


def update_fleet_screen(hostname: str, output: str, changes: dict, path: Path | None = None) -> None:
    """Reflect a master-issued change immediately without faking a node check-in."""
    target = path or fleet_nodes_path()
    with FLEET_NODES_LOCK:
        try:
            saved = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        node = saved.get("nodes", {}).get(hostname)
        if not isinstance(node, dict):
            return
        for screen in node.get("screens", []):
            if isinstance(screen, dict) and screen.get("output") == output:
                screen.update(changes)
                break
        write_json_atomic(target, saved)


def update_fleet_screen_assignment(hostname: str, output: str, channel: str, path: Path | None = None) -> None:
    update_fleet_screen(hostname, output, {"channel": channel, "kind": "standby"}, path)


def update_fleet_screen_takeover(hostname: str, output: str, takeover: dict, path: Path | None = None) -> None:
    update_fleet_screen(hostname, output, {"takeover": dict(takeover)}, path)


def request_node_assignment(node: dict, output: str, channel: str, timeout: int = 5) -> None:
    if not OUTPUT_RE.fullmatch(output) or (channel and channel not in CHANNELS):
        raise ValueError("Invalid screen assignment.")
    address = str(node.get("address", ""))
    ip = ipaddress.ip_address(address)
    if ip not in ipaddress.ip_network("100.64.0.0/10"):
        raise ValueError("The playback node does not have a private Tailscale address.")
    payload = json.dumps({"output": output, "channel": channel}).encode("utf-8")
    request = Request(
        f"http://{address}:8788/api/sync/assignment",
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "IceFieldDisplay/0.1"},
    )
    with urlopen(request, timeout=timeout) as response:
        if response.status not in (200, 202):
            raise OSError(f"HTTP {response.status}")


def request_node_takeover(node: dict, payload: dict, timeout: int = 20) -> None:
    """Schedule or cancel a temporary takeover on a private playback node."""
    address = str(node.get("address", ""))
    ip = ipaddress.ip_address(address)
    if ip not in ipaddress.ip_network("100.64.0.0/10"):
        raise ValueError("The playback node does not have a private Tailscale address.")
    if payload.get("action", "schedule") != "cancel":
        sync_request = Request(
            f"http://{address}:8788/api/sync/now", data=b"{}", method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "IceFieldDisplay/0.1"},
        )
        with urlopen(sync_request, timeout=5):
            pass
        if int(payload.get("start_at", 0)) <= int(time.time()) + 15:
            time.sleep(6)
    request = Request(
        f"http://{address}:8788/api/sync/takeover",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "IceFieldDisplay/0.1"},
    )
    with urlopen(request, timeout=timeout) as response:
        if response.status not in (200, 202):
            raise OSError(f"HTTP {response.status}")


class StateStore:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(path.with_name(f".{path.name}.lock"))

    def default(self) -> dict:
        return {
            "schema": 1,
            "revision": 1,
            "node": {"id": socket.gethostname(), "name": "Node 1"},
            "channels": {
                key: {"label": label, "kind": "standby", "source": ""}
                for key, label in CHANNELS.items()
            },
            "assignments": {},
            "takeovers": {},
        }

    def load(self) -> dict:
        with self.lock:
            if not self.path.exists():
                state = self.default()
                self.save(state)
                return state
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                broken = self.path.with_suffix(f".broken-{int(time.time())}.json")
                try:
                    self.path.replace(broken)
                except OSError:
                    pass
                state = self.default()
                self.save(state)
            channels = state.setdefault("channels", {})
            for key, label in CHANNELS.items():
                channels.setdefault(key, {"label": label, "kind": "standby", "source": ""})
            return state

    def save(self, state: dict) -> None:
        with self.lock:
            write_json_atomic(self.path, state, indent=2, durable=True)

    @staticmethod
    def validate_content(kind: str, source: str) -> tuple[str, str]:
        if kind not in KINDS:
            raise ValueError("Invalid content type.")
        source = source.strip()
        if kind == "slideshow":
            try:
                settings = json.loads(source)
            except json.JSONDecodeError as error:
                raise ValueError("The slideshow settings are invalid.") from error
            slides = settings.get("slides", [])
            if not isinstance(slides, list) or not (1 <= len(slides) <= 100):
                raise ValueError("Choose between 1 and 100 slideshow images.")
            normalized = []
            schedule_re = re.compile(r"^$|^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
            for item in slides:
                entry = {"source": item, "start": "", "end": ""} if isinstance(item, str) else item
                if not isinstance(entry, dict) or not re.fullmatch(r"/media/[a-f0-9]{32}", str(entry.get("source", ""))):
                    raise ValueError("Slideshows can use saved local images only.")
                start, end = str(entry.get("start", "")), str(entry.get("end", ""))
                if not schedule_re.fullmatch(start) or not schedule_re.fullmatch(end):
                    raise ValueError("Slide schedules must use a valid local date and time.")
                if start and end and end <= start:
                    raise ValueError("A slide's stop time must be after its start time.")
                normalized.append({"source": str(entry["source"]), "start": start, "end": end})
            seconds = max(2, min(120, int(settings.get("seconds", 8))))
            source = json.dumps({"slides": normalized, "seconds": seconds, "transition": "brand-wipe"}, separators=(",", ":"))
        elif kind in {"web", "image", "video"}:
            local_media = source.startswith("/media/") and MEDIA_ID_RE.fullmatch(source[len("/media/"):])
            parsed = urlparse(source)
            if not local_media and (parsed.scheme not in {"http", "https"} or not parsed.netloc):
                raise ValueError("Content must use a complete http:// or https:// address.")
        else:
            source = ""
        return kind, source

    def assign(self, output: str, kind: str, source: str, label: str, channel: str = "") -> dict:
        if not OUTPUT_RE.fullmatch(output):
            raise ValueError("Invalid output name.")
        channel = channel.strip()
        if channel and channel not in CHANNELS:
            raise ValueError("Invalid display channel.")
        kind, source = self.validate_content(kind, source) if not channel else ("standby", "")
        label = label.strip()[:80] or output
        with self.lock:
            state = self.load()
            state.setdefault("assignments", {})[output] = {
                "kind": kind,
                "source": source,
                "label": label,
                "channel": channel,
                "updated_at": int(time.time()),
            }
            state["revision"] = int(state.get("revision", 0)) + 1
            self.save(state)
            return state

    def schedule_takeover(self, output: str, kind: str, source: str, start_at: int, end_at: int) -> dict:
        if not OUTPUT_RE.fullmatch(output):
            raise ValueError("Invalid output name.")
        kind, source = self.validate_content(kind, source)
        if kind not in {"image", "video", "slideshow"}:
            raise ValueError("A takeover must use an image, video, or slideshow.")
        start_at, end_at = int(start_at), int(end_at)
        if start_at < 1 or end_at <= start_at:
            raise ValueError("The takeover end time must be after its start time.")
        if end_at <= int(time.time()):
            raise ValueError("The takeover must end in the future.")
        if end_at - start_at > 7 * 24 * 60 * 60:
            raise ValueError("A takeover cannot run longer than seven days.")
        with self.lock:
            state = self.load()
            if output not in state.get("assignments", {}):
                raise ValueError("That screen is not registered on this display node.")
            state.setdefault("takeovers", {})[output] = {
                "kind": kind,
                "source": source,
                "start_at": start_at,
                "end_at": end_at,
                "updated_at": int(time.time()),
            }
            state["revision"] = int(state.get("revision", 0)) + 1
            self.save(state)
            return state

    def cancel_takeover(self, output: str) -> dict:
        if not OUTPUT_RE.fullmatch(output):
            raise ValueError("Invalid output name.")
        with self.lock:
            state = self.load()
            state.setdefault("takeovers", {}).pop(output, None)
            state["revision"] = int(state.get("revision", 0)) + 1
            self.save(state)
            return state

    def save_channel(self, channel: str, kind: str, source: str) -> dict:
        if channel not in CHANNELS:
            raise ValueError("Invalid display channel.")
        kind, source = self.validate_content(kind, source)
        with self.lock:
            state = self.load()
            state.setdefault("channels", {})[channel] = {
                "label": CHANNELS[channel], "kind": kind, "source": source,
                "updated_at": int(time.time()),
            }
            state["revision"] = int(state.get("revision", 0)) + 1
            self.save(state)
            return state

    def append_video_slide(self, item: dict) -> bool:
        with self.lock:
            channel = self.load()["channels"]["video_for_screens"]
            settings = slideshow_settings(channel)
            if settings is None:
                if channel.get("kind") != "standby":
                    raise ValueError("Set Video for Screens to a local image slideshow first.")
                settings = {"slides": [], "seconds": 8}
            source = f"/media/{item['id']}"
            if any(slide_source(slide) == source for slide in settings["slides"]):
                return False
            settings["slides"].append({"source": source, "start": item.get("start", ""), "end": item.get("end", "")})
            self.save_channel("video_for_screens", "slideshow", json.dumps(settings))
            return True

    @staticmethod
    def remove_playlist_media(state: dict, media_url: str) -> bool:
        changed = False
        for group in ("channels", "assignments"):
            for content in state.get(group, {}).values():
                settings = slideshow_settings(content)
                if settings is None:
                    continue
                slides = settings["slides"]
                remaining = [slide for slide in slides if slide_source(slide) != media_url]
                if len(remaining) == len(slides):
                    continue
                changed = True
                if remaining:
                    settings["slides"] = remaining
                    content["source"] = json.dumps(settings, separators=(",", ":"))
                else:
                    content.update(kind="standby", source="")
                if group == "channels":
                    content["updated_at"] = int(time.time())
        return changed

    @staticmethod
    def resolve_assignment(state: dict, assignment: dict, output: str = "", now: int | None = None) -> dict:
        resolved = dict(assignment)
        channel = resolved.get("channel", "")
        if channel in CHANNELS:
            content = state.get("channels", {}).get(channel, {})
            resolved["kind"] = content.get("kind", "standby")
            resolved["source"] = content.get("source", "")
            resolved["channel_label"] = CHANNELS[channel]
        takeover = state.get("takeovers", {}).get(output, {}) if output else {}
        current = int(time.time()) if now is None else int(now)
        if isinstance(takeover, dict) and int(takeover.get("start_at", 0)) <= current < int(takeover.get("end_at", 0)):
            resolved.update({
                "kind": takeover.get("kind", "standby"),
                "source": takeover.get("source", ""),
                "takeover": True,
                "takeover_end_at": int(takeover.get("end_at", 0)),
            })
        return resolved


def effective_revision(state: dict, now: int | None = None) -> int:
    """Change the browser revision automatically at takeover start/end boundaries."""
    current = int(time.time()) if now is None else int(now)
    active = []
    for output, takeover in state.get("takeovers", {}).items():
        if isinstance(takeover, dict) and int(takeover.get("start_at", 0)) <= current < int(takeover.get("end_at", 0)):
            active.append(f"{output}:{takeover.get('updated_at', 0)}")
    marker = 0
    if active:
        marker = int(hashlib.sha256("|".join(sorted(active)).encode()).hexdigest()[:4], 16) or 1
    return int(state.get("revision", 0)) * 65_536 + marker


def slide_source(slide: object) -> str:
    if isinstance(slide, dict):
        return str(slide.get("source", ""))
    return slide if isinstance(slide, str) else ""


def slideshow_settings(content: dict) -> dict | None:
    if content.get("kind") != "slideshow":
        return None
    try:
        settings = json.loads(content.get("source", "{}"))
        if isinstance(settings, dict) and isinstance(settings.get("slides"), list):
            return settings
    except (json.JSONDecodeError, TypeError):
        pass
    return None


class MediaStore:
    def __init__(self, directory: Path):
        self.directory = directory
        self.index_path = directory / "media.json"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(directory / ".media.json.lock")

    def _load(self) -> dict:
        with self.lock:
            if not self.index_path.exists():
                return {"schema": 1, "items": {}}
            try:
                return json.loads(self.index_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {"schema": 1, "items": {}}

    def _save(self, index: dict) -> None:
        with self.lock:
            write_json_atomic(self.index_path, index, indent=2, durable=True)

    def list(self) -> list[dict]:
        with self.lock:
            index = self._load()
            items = []
            changed = False
            for media_id, item in list(index.get("items", {}).items()):
                path = self.directory / item.get("stored_name", "")
                if not path.is_file():
                    del index["items"][media_id]
                    changed = True
                    continue
                item = dict(item)
                item["url"] = f"/media/{media_id}"
                items.append(item)
            if changed:
                self._save(index)
        return sorted(items, key=lambda item: item.get("uploaded_at", 0), reverse=True)

    def get(self, media_id: str) -> tuple[dict, Path] | None:
        if not MEDIA_ID_RE.fullmatch(media_id):
            return None
        item = self._load().get("items", {}).get(media_id)
        if not item:
            return None
        path = self.directory / item.get("stored_name", "")
        return (item, path) if path.is_file() else None

    def get_by_hash(self, digest: str) -> tuple[dict, Path] | None:
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            return None
        for media_id, item in self._load().get("items", {}).items():
            if item.get("sha256") != digest:
                continue
            path = self.directory / item.get("stored_name", "")
            if path.is_file():
                result = dict(item)
                result.setdefault("id", media_id)
                return result, path
        return None

    def sync_manifest(self, state: dict) -> dict:
        media = []
        for item in self.list():
            suffix = Path(item["stored_name"]).suffix.lower()
            if suffix == ".svg":
                continue
            media.append({key: item.get(key, "") for key in (
                "id", "name", "kind", "content_type", "size", "sha256",
                "uploaded_at", "start", "end", "title",
            )} | {"file": f"{item['sha256']}{suffix}"})
        return {
            "schema": 1,
            "revision": int(state.get("revision", 0)),
            "generated_at": int(time.time()),
            "channels": state.get("channels", {}),
            "media": media,
        }

    def upload(self, source, original_name: str, length: int) -> dict:
        original_name = Path(original_name).name.strip()[:180]
        suffix = Path(original_name).suffix.lower()
        if suffix not in MEDIA_TYPES:
            raise ValueError("Supported files: MP4, WebM, PNG, JPEG, WebP, and SVG.")
        if length <= 0 or length > MAX_UPLOAD_BYTES:
            raise ValueError("The upload is empty or exceeds the 8 GB safety limit.")
        free = shutil.disk_usage(self.directory).free
        if length + STORAGE_RESERVE_BYTES > free:
            raise ValueError("Not enough free storage. The node always reserves at least 1 GB.")
        media_id = uuid.uuid4().hex
        stored_name = f"{media_id}{suffix}"
        final_path = self.directory / stored_name
        fd, temp_name = tempfile.mkstemp(prefix="upload-", suffix=".partial", dir=self.directory)
        digest = hashlib.sha256()
        header = bytearray()
        remaining = length
        try:
            with os.fdopen(fd, "wb") as handle:
                while remaining:
                    chunk = source.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("The upload ended before the complete file arrived.")
                    handle.write(chunk)
                    digest.update(chunk)
                    if len(header) < 4096:
                        header.extend(chunk[:4096 - len(header)])
                    remaining -= len(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            if not valid_media_signature(suffix, bytes(header)):
                raise ValueError("The file contents do not match its file extension.")
            os.replace(temp_name, final_path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        kind, content_type = MEDIA_TYPES[suffix]
        item = {"id": media_id, "name": original_name, "stored_name": stored_name, "kind": kind, "content_type": content_type, "size": length, "sha256": digest.hexdigest(), "uploaded_at": int(time.time()), "start": "", "end": "", "url": f"/media/{media_id}"}
        with self.lock:
            index = self._load()
            index.setdefault("items", {})[media_id] = {key: value for key, value in item.items() if key != "url"}
            self._save(index)
        return item

    def delete(self, media_id: str) -> bool:
        with self.lock:
            index = self._load()
            item = index.get("items", {}).pop(media_id, None)
            if not item:
                return False
            path = self.directory / item.get("stored_name", "")
            self._save(index)
            path.unlink(missing_ok=True)
            return True

    def update_title(self, media_id: str, title: str) -> dict:
        title = title.strip()
        if len(title) > 120:
            raise ValueError("Use a title of 120 characters or fewer.")
        with self.lock:
            index = self._load()
            item = index.get("items", {}).get(media_id)
            if not item or item.get("kind") != "image":
                raise ValueError("Image not found.")
            item["title"] = title
            self._save(index)
            return dict(item, id=media_id, url=f"/media/{media_id}")

    def update_schedule(self, media_id: str, start: str, end: str) -> dict:
        schedule_re = re.compile(r"^$|^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
        if not schedule_re.fullmatch(start) or not schedule_re.fullmatch(end):
            raise ValueError("Use a valid local date and time.")
        if start and end and end <= start:
            raise ValueError("The stop time must be after the start time.")
        with self.lock:
            index = self._load()
            item = index.get("items", {}).get(media_id)
            if not item:
                raise ValueError("Media item not found.")
            if item.get("kind") != "image":
                raise ValueError("Scheduling is available for slideshow images only.")
            item["start"] = start
            item["end"] = end
            self._save(index)
            result = dict(item)
            result["id"] = media_id
            result["url"] = f"/media/{media_id}"
            return result


def valid_media_signature(suffix: str, header: bytes) -> bool:
    if suffix == ".mp4":
        return len(header) >= 12 and header[4:8] == b"ftyp"
    if suffix == ".webm":
        return header.startswith(b"\x1a\x45\xdf\xa3")
    if suffix == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in {".jpg", ".jpeg"}:
        return header.startswith(b"\xff\xd8\xff")
    if suffix == ".webp":
        return len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if suffix == ".svg":
        cleaned = header.lstrip(b"\xef\xbb\xbf\x00\t\r\n ").lower()
        return b"<svg" in cleaned
    return False


def detect_wayland_outputs() -> list[dict]:
    try:
        result = subprocess.run(
            ["wlr-randr"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    outputs: list[dict] = []
    current: dict | None = None
    mode_re = re.compile(r"^\s+(\d+)x(\d+) px, .*\(.*current.*\)")
    for line in result.stdout.splitlines():
        if line and not line[0].isspace():
            name = line.split(" ", 1)[0]
            current = {"name": name, "description": line[len(name):].strip(), "enabled": False, "width": 0, "height": 0, "x": 0, "y": 0}
            outputs.append(current)
            continue
        if current is None:
            continue
        stripped = line.strip()
        if stripped == "Enabled: yes":
            current["enabled"] = True
        elif stripped.startswith("Position:"):
            try:
                position = stripped.split(":", 1)[1].strip().split(",")
                current["x"], current["y"] = int(position[0]), int(position[1])
            except (ValueError, IndexError):
                pass
        else:
            match = mode_re.match(line)
            if match:
                current["width"], current["height"] = int(match.group(1)), int(match.group(2))
    return [item for item in outputs if item["enabled"]]


def detect_x11_outputs() -> list[dict]:
    try:
        result = subprocess.run(
            ["xrandr", "--query"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    outputs: list[dict] = []
    connected_re = re.compile(
        r"^(\S+) connected(?: primary)? (\d+)x(\d+)\+(\d+)\+(\d+)(?:\s|$)"
    )
    for line in result.stdout.splitlines():
        match = connected_re.match(line)
        if not match:
            continue
        name, width, height, x, y = match.groups()
        outputs.append({
            "name": name,
            "description": line[len(name):].strip(),
            "enabled": True,
            "width": int(width),
            "height": int(height),
            "x": int(x),
            "y": int(y),
        })
    return outputs


def detect_outputs() -> list[dict]:
    """Detect active displays on Raspberry Pi Wayland or Armbian/XFCE X11."""
    outputs = detect_wayland_outputs()
    return outputs if outputs else detect_x11_outputs()


def json_bytes(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def sync_config_path() -> Path:
    return state_directory() / "sync.json"


def tv_power_status() -> dict:
    config = load_sync_config().get("tv_power", {})
    device = str(config.get("cec_device", "/dev/cec0")) if isinstance(config, dict) else "/dev/cec0"
    available = bool(shutil.which("cec-ctl") and Path(device).exists())
    status = {
        "available": available,
        "state": "unknown",
        "mode": "schedule",
        "message": "Waiting for the TV power service.",
        "next_transition": "",
    }
    try:
        saved = json.loads((state_directory() / "tv-power-status.json").read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            status.update(saved)
    except (OSError, json.JSONDecodeError):
        pass
    status["available"] = available
    return status


def request_tv_power(action: str) -> None:
    if action not in {"on", "standby"}:
        raise ValueError("Choose TV on or TV off.")
    write_json_atomic(state_directory() / "tv-power-command.json", {"action": action, "requested_at": int(time.time())})


def fleet_tv_power(hostname: str, action: str | None = None) -> dict:
    if action is not None and action not in {"on", "standby"}:
        raise ValueError("Choose TV on or TV off.")
    if not hostname or hostname == socket.gethostname():
        if action is not None:
            request_tv_power(action)
            return {"ok": True}
        return tv_power_status()
    if load_sync_config().get("mode") != "controller":
        raise ValueError("Select playback nodes from the master controller.")
    node = fleet_node(hostname)
    if not node or node.get("role") != "node":
        raise ValueError("Select a registered playback node.")
    address = ipaddress.ip_address(str(node.get("address", "")))
    if address not in ipaddress.ip_network("100.64.0.0/10"):
        raise ValueError("The playback node does not have a private Tailscale address.")
    data = json_bytes({"action": action}) if action is not None else None
    request = Request(f"http://{address}:8788/api/sync/tv-power", data=data,
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.loads(response.read(16384))


def load_sync_config(public: bool = False) -> dict:
    config = dict(SYNC_DEFAULTS)
    try:
        saved = json.loads(sync_config_path().read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            config.update(saved)
    except (OSError, json.JSONDecodeError):
        pass
    if public:
        config = dict(config)
        config["cloud_password_set"] = bool(config.pop("cloud_application_password", ""))
    return config


def save_sync_config(payload: dict) -> dict:
    current = load_sync_config()
    mode = str(payload.get("mode", current.get("mode", "node")))
    if mode not in {"controller", "node"}:
        raise ValueError("Choose master controller or playback node.")
    config = {
        "mode": mode,
        "interval_seconds": 300,
        "primary_manifest_url": str(payload.get("primary_manifest_url", current.get("primary_manifest_url", ""))).strip(),
        "cloud_manifest_url": str(payload.get("cloud_manifest_url", current.get("cloud_manifest_url", ""))).strip(),
        "cloud_api_base": str(payload.get("cloud_api_base", current.get("cloud_api_base", ""))).strip(),
        "cloud_username": str(payload.get("cloud_username", current.get("cloud_username", ""))).strip(),
        "cloud_application_password": str(payload.get("cloud_application_password", "")).strip() or current.get("cloud_application_password", ""),
    }
    if isinstance(current.get("tv_power"), dict):
        config["tv_power"] = current["tv_power"]
    for key in ("primary_manifest_url", "cloud_manifest_url", "cloud_api_base"):
        value = config[key]
        if value and urlparse(value).scheme not in {"http", "https"}:
            raise ValueError("Synchronization addresses must begin with http:// or https://.")
    write_json_atomic(sync_config_path(), config, indent=2, mode=0o600)
    return load_sync_config(public=True)


def page_shell(title: str, body: str, script: str = "") -> bytes:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<link rel="icon" type="image/png" sizes="32x32" href="{FAVICON_DATA_URI}">
<style>
:root{{--navy:#064b75;--blue:#087dbb;--orange:#ff7830;--ink:#183241;--muted:#667986;--paper:#f4f7f9;--line:#d9e2e7}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--paper);color:var(--ink);font:16px/1.45 system-ui,-apple-system,sans-serif}}
header{{background:linear-gradient(135deg,var(--navy),var(--blue));color:white;padding:26px clamp(20px,5vw,64px)}}
header h1{{margin:0;font-size:clamp(25px,4vw,40px)}} header p{{margin:5px 0 0;opacity:.86}}
main{{max-width:1100px;margin:0 auto;padding:28px 20px 60px}} .summary{{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px}}
.pill{{background:white;border:1px solid var(--line);border-radius:999px;padding:8px 14px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:20px}} .wide{{margin-bottom:20px}}
.card{{background:white;border:1px solid var(--line);border-radius:16px;padding:20px;box-shadow:0 8px 24px #064b7510}}
.card h2{{margin:0 0 5px;color:var(--navy)}} .muted{{color:var(--muted)}} label{{display:block;font-weight:700;margin:14px 0 5px}}
input,select{{width:100%;font:inherit;padding:11px;border:1px solid #aebdc6;border-radius:8px;background:white}}
button{{border:0;border-radius:9px;padding:11px 16px;background:var(--orange);color:white;font:700 15px system-ui;cursor:pointer;margin-top:16px}}
button:hover{{filter:brightness(.95)}} .return{{display:inline-block;margin:16px 0 0 10px;color:var(--navy);font-weight:700}} .status{{min-height:23px;margin-top:10px;font-weight:650}} .error{{color:#a32b22}} .success{{color:#287d4d}}
.secondary{{background:var(--navy)}} .danger{{background:#a32b22}} button:disabled{{opacity:.55;cursor:not-allowed}}
.upload-row{{display:grid;grid-template-columns:1fr auto;gap:12px;align-items:end}} .upload-row button{{margin:0}} progress{{width:100%;height:18px;margin-top:14px;accent-color:var(--orange)}}
.media-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px;margin-top:18px}} .media-item{{border:1px solid var(--line);border-radius:12px;overflow:hidden;background:#f8fafb}}
.media-preview{{height:130px;background:#031f31;display:grid;place-items:center}} .media-preview img,.media-preview video{{width:100%;height:100%;object-fit:contain}} .media-info{{padding:12px}} .media-name{{font-weight:800;overflow-wrap:anywhere}}
.media-actions{{display:flex;gap:8px;flex-wrap:wrap}} .media-actions button{{margin-top:10px;padding:8px 10px;font-size:13px}}
.takeover-media{{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:9px;margin-top:8px}} .takeover-choice{{display:flex;gap:9px;align-items:center;padding:10px;border:1px solid var(--line);border-radius:9px;background:#f8fafb;font-weight:650}} .takeover-choice input{{width:auto;margin:0;accent-color:var(--orange)}}
.node-list{{display:grid;gap:9px;margin-top:14px}} .node-row{{display:grid;grid-template-columns:minmax(180px,1fr) auto;gap:8px 18px;padding:12px 14px;border:1px solid var(--line);border-radius:10px;background:#f8fafb}} .node-row.current{{background:#fff8d8;border-color:#e6d58a}} .node-row strong{{color:var(--navy)}} .node-meta{{color:var(--muted);font-size:14px}} .node-age{{text-align:right}} .current-node{{display:inline-block;margin-left:7px;padding:2px 7px;border-radius:999px;background:#f3df83;color:#604f00;font-size:12px;font-weight:800;vertical-align:1px}} .fleet-screens{{display:grid;gap:7px;margin-top:8px}} .fleet-screen{{display:grid;grid-template-columns:minmax(180px,1fr) minmax(180px,260px);gap:8px;align-items:center}} .fleet-screen select{{padding:7px;font-size:14px}} .fleet-screen-status{{grid-column:1/-1;min-height:0;margin:0;font-size:13px}}
code{{font-size:.9em;background:#eef3f6;padding:2px 5px;border-radius:5px}}
.settings-group>summary{{cursor:pointer;color:var(--navy);font-size:23px;font-weight:800;list-style-position:outside;margin-left:20px}} .settings-group>summary::marker{{color:var(--orange)}} .settings-group[open]>summary{{margin-bottom:8px}} .settings-group-content{{margin-top:8px}} .master-control-note{{margin:4px 0 12px;padding:9px 12px;border-left:4px solid var(--orange);background:#fff5ec;color:#68422d;border-radius:4px}}
@media(max-width:620px){{.upload-row{{grid-template-columns:1fr}}.node-row{{grid-template-columns:1fr}}.node-age{{text-align:left}}.fleet-screen{{grid-template-columns:1fr}}}}
</style></head><body><header><h1>{html.escape(title)}</h1><p>Controller and Node 1</p></header><main>{body}</main><script>{script}</script></body></html>""".encode("utf-8")


def admin_page(sync_mode: str | None = None) -> bytes:
    if sync_mode is None:
        sync_mode = str(load_sync_config().get("mode", "node"))
    is_master = sync_mode == "controller"
    expanded = " open" if is_master else ""
    media_title = "Local Media Library" if is_master else "Local Media Library — Controlled by Display 01"
    content_title = "Display Content" if is_master else "Display Content — Controlled by Display 01"
    control_note = "" if is_master else '<p class="master-control-note"><strong>Shared content is synchronized from Display 01.</strong> Expand this section only when a local change or troubleshooting step is required.</p>'
    takeover_section = "" if not is_master else """
<section id="takeover-settings" class="card wide"><h2>Temporary screen takeover</h2><p class="muted">Temporarily replace any fleet screen with one image, one video, or a custom image slideshow. The screen returns to its normal assignment automatically when the duration ends.</p>
<div class="grid"><div><label>Screen</label><select id="takeover-screen"><option value="">Loading fleet screens…</option></select></div><div><label>Begin</label><input id="takeover-start" type="datetime-local"></div><div><label>Duration (minutes)</label><input id="takeover-duration" type="number" min="1" max="10080" value="60"></div><div><label>Slideshow hold (seconds)</label><input id="takeover-hold" type="number" min="2" max="120" value="8"></div></div>
<label>Takeover media</label><div id="takeover-media" class="takeover-media"></div><p class="muted">Choose one image or video, or check multiple images for a slideshow.</p>
<button id="takeover-save" type="button">Schedule takeover</button> <button id="takeover-cancel" type="button" class="danger">Cancel takeover for this screen</button><div id="takeover-result" class="status" aria-live="polite"></div></section>
"""
    body = f"""
<div class="summary"><span class="pill" id="node">Loading node…</span><span class="pill" id="health">Checking screens…</span></div>
<details id="local-media-settings" class="card wide settings-group"{expanded}><summary>{media_title}</summary><div class="settings-group-content">{control_note}<p class="muted">Upload once and play directly from this Pi, even if the website is unavailable. Supported: MP4, WebM, PNG, JPEG, WebP, and SVG.</p>
<div class="upload-row"><input id="media-file" type="file" multiple accept=".mp4,.webm,.png,.jpg,.jpeg,.webp,.svg"><button id="media-upload" type="button">Upload to this node</button></div>
<progress id="upload-progress" max="100" value="0" hidden></progress><div id="upload-status" class="status" aria-live="polite"></div><p class="muted" id="storage"></p><div id="media-items" class="media-grid"></div></div></details>
<details id="display-content-settings" class="card wide settings-group"{expanded}><summary>{content_title}</summary><div class="settings-group-content">{control_note}<p class="muted">Define each familiar Ice &amp; Field display once, then choose its name on any connected screen.</p><div id="channels" class="grid"></div></div></details>
<h2>Connected Screens</h2>
<div id="screens" class="grid"></div>
{takeover_section}
<section class="card wide" style="margin-top:24px"><h2>Attached TV power</h2><label for="tv-power-node">Display node</label><select id="tv-power-node"><option value="">This node</option></select><p class="muted" id="tv-power-detail">Checking HDMI-CEC…</p><button id="tv-power-toggle" type="button" class="secondary" disabled>Checking TV…</button><div id="tv-power-result" class="status" aria-live="polite"></div></section>
<section class="card wide" style="margin-top:24px"><h2>Fleet synchronization</h2><p class="muted">Display 01 is the master. Other nodes pull shared channels and media every five minutes, with WordPress as their recovery source.</p><div id="fleet-nodes" class="node-list"><p class="muted">Checking attached nodes…</p></div><button id="fleet-push" type="button" class="secondary" hidden>Push updates to playback nodes</button><div id="fleet-push-result" class="status" aria-live="polite"></div><a class="return" href="/sync-settings">Open synchronization settings</a></section>
<noscript><div class="card">JavaScript is required to manage screen assignments.</div></noscript>
"""
    script = r"""
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const size = bytes => {const units=['B','KB','MB','GB'];let n=Number(bytes)||0,i=0;while(n>=1024&&i<3){n/=1024;i++;}return `${n.toFixed(i?1:0)} ${units[i]}`;};
let currentData={media:[],outputs:[],state:{assignments:{}}};
async function loadStatus(){
  const response = await fetch('/api/status', {cache:'no-store'});
  const data = await response.json(); currentData=data;
  document.querySelector('#node').textContent = `${data.state.node.name} · ${data.state.node.id}`;
  document.querySelector('#health').textContent = `${data.outputs.length} connected screen${data.outputs.length === 1 ? '' : 's'}`;
  document.querySelector('#storage').textContent=`Local storage: ${size(data.storage.free)} free of ${size(data.storage.total)}`;
  renderMedia(data); renderChannels(data); renderScreens(data); if(!document.querySelector('#tv-power-node').value)renderTvPower(data.tv_power||{}); renderTakeoverMedia(data); document.querySelector('#fleet-push').hidden=data.sync_mode!=='controller'; loadFleetNodes();
}
function fleetScreenMarkup(node,screen,canManage){const labels={schedule:'Schedule',pricing:'Pricing',rules:'Public Skating Rules',video_for_screens:'Video for Screens'},channel=screen.channel||'',custom=!channel&&screen.kind&&screen.kind!=='standby',display=labels[channel]||(custom?'Custom content':'Standby'),customOption=custom?'<option value="__custom" selected disabled>Custom content</option>':'',options=customOption+[['','Standby'],...Object.entries(labels)].map(([value,label])=>`<option value="${value}"${!custom&&value===channel?' selected':''}>${label}</option>`).join(''),takeover=screen.takeover||{},now=Math.floor(Date.now()/1000),takeoverText=takeover.end_at>now?(takeover.start_at<=now?`<div class="node-meta"><strong>Temporary takeover active</strong> until ${new Date(takeover.end_at*1000).toLocaleString()}</div>`:`<div class="node-meta"><strong>Takeover scheduled</strong> for ${new Date(takeover.start_at*1000).toLocaleString()}</div>`):'';return `<div class="fleet-screen"><div><strong>${esc(screen.name||screen.output)}</strong><div class="node-meta">${esc(screen.output)} · Normal display: ${esc(display)}</div>${takeoverText}</div>${canManage?`<select data-fleet-host="${esc(node.hostname)}" data-fleet-output="${esc(screen.output)}" data-saved="${esc(custom?'__custom':channel)}" aria-label="Content shown on ${esc(screen.name||screen.output)}">${options}</select>`:''}<div class="status fleet-screen-status" aria-live="polite"></div></div>`;}
async function loadFleetNodes(){const root=document.querySelector('#fleet-nodes');try{const response=await fetch('/api/sync/nodes',{cache:'no-store'}),data=await response.json();if(!response.ok)throw new Error(data.error||'Could not read attached nodes.');renderTakeoverScreens(data.nodes||[]);renderTvPowerNodes(data);if(!data.nodes.length){root.innerHTML='<p class="muted">No display nodes are registered yet.</p>';return;}const now=Date.now();root.innerHTML=data.nodes.map(node=>{const updated=new Date(Number(node.last_updated)*1000),age=Math.max(0,now-updated.getTime()),master=node.role==='master',current=node.hostname===data.current_hostname,state=master?'Master controller':age>15*60*1000?'Check-in overdue':'Recently synced',dateLabel=master?'Content updated':'Last synced',screens=node.screens||[],screenText=screens.length?`<div class="fleet-screens">${screens.map(screen=>fleetScreenMarkup(node,screen,data.can_manage)).join('')}</div>`:'<div class="node-meta">Screens: Not named yet</div>';return `<div class="node-row${current?' current':''}"><div><strong>${esc(node.hostname)}</strong>${current?'<span class="current-node">Current node</span>':''}<div class="node-meta">${master?'Master':'Playback node'} · Revision ${Number(node.revision)||0} · ${esc(node.address||'Private network')}</div>${screenText}</div><div class="node-age"><strong>${state}</strong><div class="node-meta">${dateLabel} ${updated.toLocaleString()}</div></div></div>`;}).join('');root.querySelectorAll('[data-fleet-host]').forEach(select=>select.addEventListener('change',saveFleetAssignment));}catch(error){root.innerHTML=`<p class="error">${esc(error.message)}</p>`;}}
function renderTakeoverMedia(data){const root=document.querySelector('#takeover-media');if(!root)return;root.innerHTML=(data.media||[]).filter(item=>item.kind==='image'||item.kind==='video').map(item=>`<label class="takeover-choice"><input type="checkbox" value="${esc(item.url)}" data-kind="${esc(item.kind)}"><span>${esc(item.title||item.name)} <small>(${esc(item.kind)})</small></span></label>`).join('')||'<p class="muted">Upload takeover media to the Local Media Library first.</p>';}
function renderTakeoverScreens(nodes){const select=document.querySelector('#takeover-screen');if(!select)return;const previous=select.value,options=[];(nodes||[]).forEach(node=>(node.screens||[]).forEach(screen=>options.push(`<option value="${esc(JSON.stringify({hostname:node.hostname,output:screen.output}))}">${esc(screen.name||screen.output)} — ${esc(node.hostname)}</option>`)));select.innerHTML=options.join('')||'<option value="">No fleet screens found</option>';if([...select.options].some(option=>option.value===previous))select.value=previous;}
function takeoverPayload(action='schedule'){const target=JSON.parse(document.querySelector('#takeover-screen').value||'{}'),selected=[...document.querySelectorAll('#takeover-media input:checked')],duration=Math.max(1,Math.min(10080,Number(document.querySelector('#takeover-duration').value)||60)),startValue=document.querySelector('#takeover-start').value,startAt=startValue?Math.floor(new Date(startValue).getTime()/1000):Math.floor(Date.now()/1000);if(!target.hostname||!target.output)throw new Error('Choose a screen.');if(action==='cancel')return {...target,action};if(!selected.length)throw new Error('Choose takeover media.');const kinds=selected.map(option=>option.dataset.kind);if(selected.length>1&&kinds.some(kind=>kind!=='image'))throw new Error('A slideshow can contain images only.');let kind=selected.length>1?'slideshow':kinds[0],source=selected[0].value;if(kind==='slideshow'){const hold=Math.max(2,Math.min(120,Number(document.querySelector('#takeover-hold').value)||8));source=JSON.stringify({slides:selected.map(option=>option.value),seconds:hold});}return {...target,action,kind,source,start_at:startAt,end_at:startAt+duration*60};}
async function saveTakeover(action='schedule'){const result=document.querySelector('#takeover-result'),button=document.querySelector(action==='cancel'?'#takeover-cancel':'#takeover-save');try{const payload=takeoverPayload(action);button.disabled=true;result.className='status';result.textContent=action==='cancel'?'Cancelling takeover…':'Scheduling takeover…';const response=await fetch('/api/sync/takeover',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}),data=await response.json();if(!response.ok)throw new Error(data.error||'Could not update the takeover.');result.classList.add('success');result.textContent=action==='cancel'?'Takeover cancelled; the normal screen is restored.':'Takeover scheduled. The normal screen will return automatically.';setTimeout(loadStatus,1200);}catch(error){result.className='status error';result.textContent=error.message;}finally{button.disabled=false;}}
async function saveFleetAssignment(event){const select=event.currentTarget,status=select.closest('.fleet-screen').querySelector('.fleet-screen-status'),previous=select.dataset.saved||'';select.disabled=true;status.className='status fleet-screen-status';status.textContent='Updating screen…';try{const response=await fetch('/api/sync/assignment',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({hostname:select.dataset.fleetHost,output:select.dataset.fleetOutput,channel:select.value})}),data=await response.json();if(!response.ok)throw new Error(data.error||'Could not change this screen.');select.dataset.saved=select.value;status.classList.add('success');status.textContent='Screen updated.';setTimeout(loadFleetNodes,1500);}catch(error){select.value=previous;status.classList.add('error');status.textContent=error.message;}finally{select.disabled=false;}}
async function pushFleetSync(){const button=document.querySelector('#fleet-push'),result=document.querySelector('#fleet-push-result');button.disabled=true;result.className='status';result.textContent='Requesting updates…';try{const response=await fetch('/api/sync/push',{method:'POST'}),data=await response.json();if(!response.ok)throw new Error(data.error||'Could not request node updates.');const successful=(data.results||[]).filter(item=>item.ok).length,failed=(data.results||[]).length-successful;result.classList.add(failed?'error':'success');result.textContent=`Update requested on ${successful} node${successful===1?'':'s'}${failed?`; ${failed} could not be reached`:''}.`;setTimeout(loadFleetNodes,2500);}catch(error){result.classList.add('error');result.textContent=error.message;}finally{button.disabled=false;}}
function renderTvPower(power){const button=document.querySelector('#tv-power-toggle'),detail=document.querySelector('#tv-power-detail');if(!power.available){button.disabled=true;button.textContent='HDMI-CEC unavailable';detail.textContent=power.message||'This Pi does not currently have an HDMI-CEC connection.';return;}button.disabled=false;button.dataset.action=power.state==='on'?'standby':'on';button.textContent=power.state==='on'?'Turn TV off':'Turn TV on';const mode=power.mode==='manual'?'Manual override active':'Following rink schedule';const next=power.next_transition?` Next automatic transition: ${new Date(power.next_transition).toLocaleString()}.`:'';detail.textContent=`${mode}. Last requested state: ${power.state==='standby'?'off':power.state}.${next}`;}
function renderTvPowerNodes(data){
  const picker=document.querySelector('#tv-power-node'),previous=picker.value;
  picker.replaceChildren(new Option('This node',''));
  if(data.can_manage)for(const node of data.nodes||[]){
    if(node.hostname!==data.current_hostname)picker.add(new Option(node.hostname,node.hostname));
  }
  picker.value=[...picker.options].some(option=>option.value===previous)?previous:'';
}
async function loadTvPower(){
  const picker=document.querySelector('#tv-power-node'),hostname=picker.value;
  try {
    const response=await fetch('/api/tv-power?hostname='+encodeURIComponent(hostname),{cache:'no-store'});
    const power=await response.json();
    if(!response.ok)throw new Error(power.error||'Could not read TV power.');
    if(picker.value===hostname)renderTvPower(power);
  } catch(error){
    if(picker.value===hostname)renderTvPower({available:false,message:error.message});
  }
}
async function toggleTvPower(){
  const button=document.querySelector('#tv-power-toggle'),result=document.querySelector('#tv-power-result');
  const picker=document.querySelector('#tv-power-node'),hostname=picker.value,action=button.dataset.action;
  button.disabled=true;picker.disabled=true;result.className='status';result.textContent='Sending TV command…';
  try {
    const response=await fetch('/api/tv-power',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({hostname,action})});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||'Could not control the TV.');
    result.classList.add('success');
    result.textContent=action==='on'?'TV power-on requested.':'TV standby requested.';
    setTimeout(loadTvPower,1800);
  } catch(error){result.classList.add('error');result.textContent=error.message;button.disabled=false;}
  finally{picker.disabled=false;}
}
function renderMedia(data){
  const root=document.querySelector('#media-items');root.innerHTML='';
  const videoChannel=data.state.channels.video_for_screens;
  const members=new Set();
  if(videoChannel?.kind==='slideshow'){
    try {
      for(const slide of JSON.parse(videoChannel.source).slides)members.add(typeof slide==='string'?slide:slide?.source);
    } catch(error) { console.warn('Could not read saved slideshow membership.',error); }
  }
  if(!data.media.length){root.innerHTML='<p class="muted">No local media has been uploaded yet.</p>';return;}
  data.media.forEach(item=>{const card=document.createElement('article');card.className='media-item';const preview=item.kind==='video'?`<video src="${esc(item.url)}" muted controls preload="metadata"></video>`:`<img src="${esc(item.url)}" alt="">`;
    const schedule=item.kind==='image'?`<details><summary>Slide title and schedule</summary><label>Slide title (optional)</label><input class="media-title" maxlength="120" value="${esc(item.title||'')}" placeholder="${esc(item.name)}"><button class="secondary save-title" type="button">Save title</button><label>Starts showing (optional)</label><input class="media-start" type="datetime-local" value="${esc(item.start||'')}"><label>Stops showing (optional)</label><input class="media-end" type="datetime-local" value="${esc(item.end||'')}"><button class="secondary schedule" type="button">Save schedule</button></details>`:'';
    const membership=item.kind!=='image'?'':members.has(item.url)
      ?'<span class="status success">Currently in slideshow</span>'
      :'<button class="secondary add-slide" type="button">Add to slideshow</button>';
    card.innerHTML=`<div class="media-preview">${preview}</div><div class="media-info"><div class="media-name">${esc(item.title||item.name)}</div><div class="muted">${esc(item.kind)} · ${size(item.size)}</div>${schedule}<div class="media-actions">${membership}<button class="secondary all">Use on all screens</button><button class="danger remove">Remove</button></div><div class="status" aria-live="polite"></div></div>`;
    card.querySelector('.add-slide')?.addEventListener('click',()=>addMediaSlide(item,card));
    card.querySelector('.all').addEventListener('click',()=>assignAll(item,card));card.querySelector('.remove').addEventListener('click',()=>removeMedia(item,card));const scheduleButton=card.querySelector('.schedule');if(scheduleButton){scheduleButton.addEventListener('click',()=>saveMediaSchedule(item,card));card.querySelector('.save-title').addEventListener('click',()=>saveMediaTitle(item,card));}root.appendChild(card);});
}
function mediaOptions(data){return data.media.map(item=>`<option value="${esc(item.url)}" data-kind="${esc(item.kind)}">${esc(item.title||item.name)} (${esc(item.kind)})</option>`).join('');}
function slideshowEditor(data,saved){let config={slides:[],seconds:8};if(saved.kind==='slideshow'){try{config=JSON.parse(saved.source)}catch(e){}}const selected=new Set((config.slides||[]).map(item=>typeof item==='string'?item:item.source)),positions=new Map([...selected].map((url,index)=>[url,index])),images=data.media.filter(item=>item.kind==='image').sort((a,b)=>(positions.get(a.url)??Infinity)-(positions.get(b.url)??Infinity)||a.name.localeCompare(b.name,undefined,{numeric:true}));return `<div class="slideshow-editor" hidden><label>Slides in playback order</label><p class="muted">Choose one or more saved images. Edit titles and dates in the Media Library.</p><select class="slide-choices" multiple size="8">${images.map(item=>`<option value="${esc(item.url)}"${selected.has(item.url)?' selected':''}>${esc(item.title||item.name)}</option>`).join('')}</select><label>Seconds per slide</label><input class="slide-seconds" type="number" min="2" max="120" value="${Number(config.seconds)||8}"></div>`;}
function renderChannels(data){
  const labels={schedule:'Schedule',pricing:'Pricing',rules:'Public Skating Rules',video_for_screens:'Video for Screens'},root=document.querySelector('#channels');root.innerHTML='';
  Object.entries(labels).forEach(([key,label])=>{const saved=data.state.channels[key]||{kind:'standby',source:''},card=document.createElement('section');card.className='card';
    card.innerHTML=`<h2>${esc(label)}</h2><form><input type="hidden" name="channel" value="${esc(key)}"><label>Content source</label><select name="kind"><option value="standby">Not configured yet</option><option value="web">Web page</option><option value="image">Local or web image</option><option value="video">Local or web video</option><option value="slideshow">Local image slideshow</option></select><div class="channel-source"><label>Saved local media (optional)</label><select class="media-choice"><option value="">Enter an external address below</option>${mediaOptions(data)}</select><label>Complete web address or local media address</label><input name="source" inputmode="url" placeholder="https://…" value="${saved.kind==='slideshow'?'':esc(saved.source||'')}"></div>${slideshowEditor(data,saved)}<button type="submit">Save ${esc(label)}</button><div class="status" aria-live="polite"></div></form>`;
    const kind=card.querySelector('select[name=kind]'),media=card.querySelector('.media-choice'),source=card.querySelector('.channel-source'),slides=card.querySelector('.slideshow-editor'),input=card.querySelector('input[name=source]');kind.value=saved.kind;if(saved.source.startsWith('/media/'))media.value=saved.source;
    const sync=()=>{source.hidden=kind.value==='standby'||kind.value==='slideshow';slides.hidden=kind.value!=='slideshow';[...media.options].forEach((option,i)=>{if(i)option.hidden=option.dataset.kind!==kind.value;});};media.addEventListener('change',()=>{if(media.value){input.value=media.value;kind.value=media.selectedOptions[0].dataset.kind;sync();}});kind.addEventListener('change',sync);sync();card.querySelector('form').addEventListener('submit',saveChannel);root.appendChild(card);});
}
function renderScreens(data){
  const root = document.querySelector('#screens'); root.innerHTML = '';
  if(!data.outputs.length){ root.innerHTML='<section class="card"><h2>No active screens</h2><p class="muted">Connect a display, then reload this page.</p></section>'; return; }
  data.outputs.forEach((output,index)=>{
    const saved=data.state.assignments[output.name] || {kind:'standby',source:'',label:`Screen ${index+1}`};
    const card=document.createElement('section'); card.className='card';
    const choices=mediaOptions(data),channel=saved.channel||'';
    card.innerHTML=`<h2>${esc(saved.label || `Screen ${index+1}`)}</h2><p class="muted">Hardware port <code>${esc(output.name)}</code> · ${output.width}×${output.height}</p>
      <form><input type="hidden" name="output" value="${esc(output.name)}">
      <label>Screen name</label><input name="label" maxlength="80" placeholder="Lobby 1 or Warm Room 1" value="${esc(saved.label || `Screen ${index+1}`)}"><p class="muted">Use a location name people will recognize. The hardware port above remains unchanged.</p>
      <label>What should this screen show?</label><select name="channel"><option value="">Custom content</option><option value="schedule">Schedule</option><option value="pricing">Pricing</option><option value="rules">Public Skating Rules</option><option value="video_for_screens">Video for Screens</option></select>
      <div class="custom-content"><label>Custom content type</label><select name="kind">
        <option value="standby">Ice & Field standby screen</option><option value="web">Web page</option><option value="image">Image</option><option value="video">Video</option>
      </select><div class="source"><label>Saved local media (optional)</label><select class="media-choice"><option value="">Enter an external address below</option>${choices}</select><label>Complete web address or local media address</label><input name="source" inputmode="url" placeholder="https://…" value="${esc(saved.source || '')}"></div>
      </div><button type="submit">Apply to this screen</button><a class="return" href="/display/${encodeURIComponent(output.name)}">Return to screen</a><div class="status" aria-live="polite"></div></form>`;
    const channelSelect=card.querySelector('select[name=channel]'),custom=card.querySelector('.custom-content'),select=card.querySelector('select[name=kind]');channelSelect.value=channel;select.value=saved.kind;
    const source=card.querySelector('.source'),media=card.querySelector('.media-choice'),sourceInput=card.querySelector('input[name=source]');if(saved.source.startsWith('/media/'))media.value=saved.source;
    const sync=()=>{custom.hidden=!!channelSelect.value;source.hidden=select.value==='standby';[...media.options].forEach((option,i)=>{if(i)option.hidden=option.dataset.kind!==select.value;});};media.addEventListener('change',()=>{if(media.value){sourceInput.value=media.value;select.value=media.selectedOptions[0].dataset.kind;sync();}});channelSelect.addEventListener('change',sync);select.addEventListener('change',sync);sync();
    card.querySelector('form').addEventListener('submit',saveAssignment); root.appendChild(card);
  });
}
async function saveAssignment(event){
  event.preventDefault(); const form=event.currentTarget; const status=form.querySelector('.status'); status.className='status'; status.textContent='Applying…';
  const payload=Object.fromEntries(new FormData(form).entries());
  try{ const response=await fetch('/api/assign',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}); const data=await response.json(); if(!response.ok) throw new Error(data.error || 'Could not save.'); status.classList.add('success'); status.textContent='Saved. The screen will update momentarily.'; setTimeout(loadStatus,900); }
  catch(error){status.classList.add('error'); status.textContent=error.message;}
}
async function saveChannel(event){event.preventDefault();const form=event.currentTarget,status=form.querySelector('.status'),payload=Object.fromEntries(new FormData(form).entries());if(payload.kind==='slideshow'){const selected=[...form.querySelector('.slide-choices').selectedOptions].map(option=>option.value);payload.source=JSON.stringify({slides:selected.map(source=>{const item=currentData.media.find(media=>media.url===source)||{};return {source,start:item.start||'',end:item.end||''};}),seconds:Number(form.querySelector('.slide-seconds').value)||8,transition:'brand-wipe'});}status.className='status';status.textContent='Saving…';try{const response=await fetch('/api/channel',{method:'POST',headers:{'Content-Type':'application/json'} ,body:JSON.stringify(payload)}),data=await response.json();if(!response.ok)throw new Error(data.error||'Could not save.');status.classList.add('success');status.textContent='Saved. Screens using this content will update momentarily.';setTimeout(loadStatus,900);}catch(error){status.classList.add('error');status.textContent=error.message;}}
async function saveMediaSchedule(item,card){const status=card.querySelector('.status'),button=card.querySelector('.schedule');status.className='status';status.textContent='Saving schedule…';button.disabled=true;try{const response=await fetch('/api/media/schedule',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:item.id,start:card.querySelector('.media-start').value,end:card.querySelector('.media-end').value})}),data=await response.json();if(!response.ok)throw new Error(data.error||'Could not save schedule.');status.classList.add('success');status.textContent='Schedule saved. Any playlists using this image will update momentarily.';setTimeout(loadStatus,900);}catch(error){status.classList.add('error');status.textContent=error.message;}finally{button.disabled=false;}}
async function uploadMedia(){const input=document.querySelector('#media-file'),files=[...input.files],button=document.querySelector('#media-upload'),progress=document.querySelector('#upload-progress'),status=document.querySelector('#upload-status');status.className='status';if(!files.length){status.classList.add('error');status.textContent='Choose one or more files first.';return;}button.disabled=true;progress.hidden=false;progress.value=0;let completed=0;try{for(const file of files){status.textContent=`Uploading ${completed+1} of ${files.length}: ${file.name}`;await new Promise((resolve,reject)=>{const request=new XMLHttpRequest();request.open('POST',`/api/media/upload?filename=${encodeURIComponent(file.name)}`);request.setRequestHeader('Content-Type','application/octet-stream');request.upload.onprogress=event=>{if(event.lengthComputable)progress.value=Math.round(((completed+(event.loaded/event.total))/files.length)*100);};request.onload=()=>{let data={};try{data=JSON.parse(request.responseText);}catch(e){}if(request.status<200||request.status>=300){reject(new Error(data.error||`Upload failed for ${file.name}.`));return;}resolve();};request.onerror=()=>reject(new Error(`The connection ended while uploading ${file.name}.`));request.send(file);});completed++;progress.value=Math.round(completed/files.length*100);}status.classList.add('success');status.textContent=`${completed} file${completed===1?'':'s'} uploaded and stored locally.`;input.value='';await loadStatus();}catch(error){status.classList.add('error');status.textContent=`${completed} of ${files.length} uploaded. ${error.message}`;}finally{button.disabled=false;}}
async function assignAll(item,card){const status=card.querySelector('.status');status.className='status';status.textContent='Applying…';try{for(const output of currentData.outputs){const saved=currentData.state.assignments[output.name]||{};const response=await fetch('/api/assign',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({output:output.name,kind:item.kind,source:item.url,label:saved.label||output.name})});if(!response.ok){const data=await response.json();throw new Error(data.error||'Could not update every screen.');}}status.classList.add('success');status.textContent='Assigned to all connected screens.';setTimeout(loadStatus,900);}catch(error){status.classList.add('error');status.textContent=error.message;}}
async function saveMediaTitle(item,card){
  const status=card.querySelector('.status'),button=card.querySelector('.save-title');
  button.disabled=true;status.className='status';status.textContent='Saving title…';
  try {
    const response=await fetch('/api/media/title',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:item.id,title:card.querySelector('.media-title').value})});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||'Could not save the title.');
    await loadStatus();
  } catch(error){status.className='status error';status.textContent=error.message;}
  finally{button.disabled=false;}
}
function showQueuedFleetPush(deadline){
  if(!deadline)return;
  const result=document.querySelector('#fleet-push-result');
  result.className='status';
  result.textContent=`Fleet push scheduled for ${new Date(deadline*1000).toLocaleTimeString()}. Push now to send it sooner.`;
}
async function addMediaSlide(item,card){
  const status=card.querySelector('.status[aria-live]'),button=card.querySelector('.add-slide');
  button.disabled=true;status.className='status';status.textContent='Adding to slideshow…';
  try {
    const response=await fetch('/api/media/add-slide',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:item.id})});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||'Could not add the slide.');
    await loadStatus();
    showQueuedFleetPush(data.fleet_push_at);
  } catch(error){status.className='status error';status.textContent=error.message;}
  finally{button.disabled=false;}
}
async function removeMedia(item,card){
  if(!confirm(`Remove “${item.title||item.name}” from this node and its playlists?`))return;
  const status=card.querySelector('.status'),button=card.querySelector('.remove');
  button.disabled=true;status.className='status';status.textContent='Removing…';
  try {
    const response=await fetch(`/api/media/${item.id}`,{method:'DELETE'}),data=await response.json();
    if(!response.ok)throw new Error(data.error||'Could not remove this file.');
    await loadStatus();
    showQueuedFleetPush(data.fleet_push_at);
  } catch(error){status.className='status error';status.textContent=error.message;}
  finally{button.disabled=false;}
}
document.querySelector('#media-upload').addEventListener('click',uploadMedia);
document.querySelector('#tv-power-toggle').addEventListener('click',toggleTvPower);
document.querySelector('#tv-power-node').addEventListener('change',()=>{
  document.querySelector('#tv-power-toggle').disabled=true;
  document.querySelector('#tv-power-detail').textContent='Checking HDMI-CEC…';
  document.querySelector('#tv-power-result').textContent='';
  loadTvPower();
});
document.querySelector('#fleet-push').addEventListener('click',pushFleetSync);
const takeoverSave=document.querySelector('#takeover-save'),takeoverCancel=document.querySelector('#takeover-cancel'),takeoverStart=document.querySelector('#takeover-start');
if(takeoverSave){takeoverSave.addEventListener('click',()=>saveTakeover('schedule'));takeoverCancel.addEventListener('click',()=>saveTakeover('cancel'));const now=new Date(Date.now()-new Date().getTimezoneOffset()*60000);takeoverStart.value=now.toISOString().slice(0,16);}
loadStatus().catch(error=>{document.querySelector('#health').textContent='Controller unavailable'; document.querySelector('#screens').innerHTML=`<section class="card error">${esc(error.message)}</section>`;});
"""
    return page_shell(APP_NAME, body, script)


def sync_settings_page() -> bytes:
    body = """
<section class="card wide"><h2>Controller role</h2><p class="muted">Only Display 01 should normally be the master. Playback nodes retain local screen assignments but pull shared content.</p>
<label>Role</label><select id="mode"><option value="controller">Master controller</option><option value="node">Playback node</option></select>
<label>Display 01 manifest address</label><input id="primary_manifest_url">
<label>WordPress recovery manifest</label><input id="cloud_manifest_url">
<label>WordPress cloud API base</label><input id="cloud_api_base">
<label>WordPress username</label><input id="cloud_username" autocomplete="username">
<label>WordPress application password</label><input id="cloud_application_password" type="password" autocomplete="new-password" placeholder="Leave blank to keep the saved password">
<button id="save">Save settings</button> <button id="sync" class="secondary">Sync now</button><a class="return" href="/">Back to controller</a><div id="result" class="status" aria-live="polite"></div></section>
"""
    script = r"""
const fields=['mode','primary_manifest_url','cloud_manifest_url','cloud_api_base','cloud_username'];
async function load(){const r=await fetch('/api/sync/settings',{cache:'no-store'}),d=await r.json();fields.forEach(k=>document.querySelector('#'+k).value=d[k]||'');if(d.cloud_password_set)document.querySelector('#cloud_application_password').placeholder='Saved — leave blank to keep it';}
document.querySelector('#save').onclick=async()=>{const result=document.querySelector('#result'),payload={};[...fields,'cloud_application_password'].forEach(k=>payload[k]=document.querySelector('#'+k).value);result.textContent='Saving…';const r=await fetch('/api/sync/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}),d=await r.json();result.className='status '+(r.ok?'success':'error');result.textContent=r.ok?'Saved. The role and five-minute synchronization settings are active.':d.error;};
document.querySelector('#sync').onclick=async()=>{const result=document.querySelector('#result');result.textContent='Synchronization requested…';const r=await fetch('/api/sync/now',{method:'POST'});result.className='status '+(r.ok?'success':'error');result.textContent=r.ok?'Sync requested. Check again in a few seconds.':'Could not request synchronization.';};load();
"""
    return page_shell("Fleet Synchronization", body, script)


def display_page(output: str, assignment: dict, revision: int) -> bytes:
    kind = assignment.get("kind", "standby")
    source = html.escape(assignment.get("source", ""), quote=True)
    label = html.escape(assignment.get("label", output))
    current_channel = assignment.get("channel", "")
    slideshow_script = ""
    if kind == "web":
        if current_channel == "schedule" and not assignment.get("takeover"):
            content = (
                f'<div class="web-frame" hidden><iframe data-source="{source}" title="{label}" allow="autoplay; fullscreen"></iframe></div>'
                '<div class="offline-schedule"><header><img src="/assets/ice-and-field-logo-white.svg" alt="Ice &amp; Field">'
                '<h1>Today’s Schedule</h1><div class="schedule-clock"><strong data-schedule-clock></strong>'
                '<span data-schedule-date></span></div></header>'
                '<main data-schedule-content></main>'
                '<footer data-schedule-status>Connecting to the schedule…</footer></div>'
                '<script defer src="/assets/offline-schedule.js"></script>'
                '<link rel="stylesheet" href="/assets/offline-schedule.css">'
            )
        else:
            content = f'<div class="web-frame"><iframe src="{source}" title="{label}" allow="autoplay; fullscreen"></iframe></div>'
    elif kind == "image":
        content = f'<img src="{source}" alt="{label}">'
    elif kind == "video":
        content = f'<video src="{source}" autoplay muted loop playsinline></video>'
    elif kind == "slideshow":
        try:
            slideshow = json.loads(assignment.get("source", "{}"))
        except json.JSONDecodeError:
            slideshow = {}
        slides = []
        for item in slideshow.get("slides", []):
            entry = {"source": item, "start": "", "end": ""} if isinstance(item, str) else item
            if isinstance(entry, dict) and re.fullmatch(r"/media/[a-f0-9]{32}", str(entry.get("source", ""))):
                slides.append({"source": str(entry["source"]), "start": str(entry.get("start", "")), "end": str(entry.get("end", ""))})
        seconds = max(2, min(120, int(slideshow.get("seconds", 8))))
        first = html.escape(slides[0]["source"], quote=True) if slides else ""
        content = f'<style>.slideshow,.slide-current{{position:fixed;inset:0;width:100%;height:100%;background:#000}}.slide-current{{object-fit:contain}}.brand-wipe{{position:fixed;z-index:8;inset:0;display:grid;grid-template-columns:repeat(4,1fr);pointer-events:none;transform:translate3d(100%,0,0);will-change:transform;backface-visibility:hidden}}.brand-wipe i{{display:block}}</style><div class="slideshow"><img class="slide-current" src="{first}" alt="{label}"><div class="brand-wipe" aria-hidden="true"><i></i><i></i><i></i><i></i></div></div>'
        slides_json = json.dumps(slides).replace("<", "\\u003c")
        slideshow_script = f"const scheduledSlides={slides_json};let slideIndex=0,slideBusy=false;const slideImage=document.querySelector('.slide-current'),wipe=document.querySelector('.brand-wipe'),wipeBands=[...wipe.children],brandColors=['#003b5c','#33b6ff','#ff8033','#ffc600'],wipeHalf=140;function activeSlides(){{const now=new Date();return scheduledSlides.filter(item=>(!item.start||now>=new Date(item.start))&&(!item.end||now<new Date(item.end)));}}function prepareWipe(){{const colors=[...brandColors].sort(()=>Math.random()-.5),weights=Array.from({{length:4}},()=>.6+Math.random()*.8),total=weights.reduce((sum,value)=>sum+value,0);wipe.style.gridTemplateColumns=weights.map(value=>`${{(value/total*100).toFixed(2)}}%`).join(' ');wipeBands.forEach((band,index)=>band.style.background=colors[index]);}}async function runWipe(source,index){{prepareWipe();let cover,uncover;try{{cover=wipe.animate([{{transform:'translate3d(100%,0,0)'}},{{transform:'translate3d(0,0,0)'}}],{{duration:wipeHalf,easing:'cubic-bezier(.2,.4,.6,.8)',fill:'forwards'}});await cover.finished;slideImage.src=source;slideIndex=index;uncover=wipe.animate([{{transform:'translate3d(0,0,0)'}},{{transform:'translate3d(-100%,0,0)'}}],{{duration:wipeHalf,easing:'cubic-bezier(.4,.2,.8,.6)',fill:'forwards'}});await uncover.finished;}}finally{{wipe.style.transform='translate3d(100%,0,0)';if(cover)cover.cancel();if(uncover)uncover.cancel();slideBusy=false;}}}}function nextSlide(){{const slides=activeSlides();if(slideBusy||!slides.length)return;if(!slides.some(item=>item.source===slideImage.getAttribute('src')))slideIndex=-1;if(slides.length===1&&slides[0].source===slideImage.getAttribute('src'))return;slideBusy=true;const next=(slideIndex+1)%slides.length,preload=new Image();preload.onload=()=>{{runWipe(slides[next].source,next);}};preload.onerror=()=>{{slideBusy=false;}};preload.src=slides[next].source;}}prepareWipe();const initial=activeSlides();if(initial.length){{slideImage.src=initial[0].source;}}setInterval(nextSlide,{seconds * 1000});"
        content += f"<script>{slideshow_script}</script>"
    else:
        content = f'<div class="standby"><div class="brand"><img src="/assets/ice-and-field-logo-white.svg" alt="Ice &amp; Field" onerror="if(!this.dataset.fallback){{this.dataset.fallback=\'1\';this.src=\'/assets/ice-and-field-logo-white.png\'}}else{{this.hidden=true;this.nextElementSibling.hidden=false}}"><div class="mark" hidden>I&amp;F</div></div><h1>{label}</h1><p>Display Ready</p></div>'
    channel_buttons = "".join(
        f'<button type="button" data-channel="{key}"{(" disabled" if current_channel == key else "")}>{html.escape(channel_label)}</button>'
        for key, channel_label in CHANNELS.items()
    )
    output_json = json.dumps(output).replace("<", "\\u003c")
    label_json = json.dumps(assignment.get("label", output)).replace("<", "\\u003c")
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{label}</title><style>*{{box-sizing:border-box;cursor:none!important}}html,body{{margin:0;width:100%;height:100%;overflow:hidden;background:#031f31}}.web-frame{{position:fixed;inset:0;overflow:hidden;background:#000}}.web-frame iframe{{display:block;border:0;width:calc(100% + 24px);height:100%;background:#000;pointer-events:none}}body>img,video{{border:0;width:100%;height:100%;object-fit:contain;background:#000}}.standby{{height:100%;display:grid;place-content:center;text-align:center;color:white;font:24px system-ui;background:radial-gradient(circle at 50% 30%,#087dbb,#043c5e 55%,#021923)}}.brand img{{display:block;width:min(46vw,560px);height:auto;margin:auto;background:transparent}}.mark{{margin:auto;width:120px;height:120px;border-radius:50%;display:grid;place-content:center;background:#ff7830;font-size:44px;font-weight:900}}[hidden]{{display:none!important}}h1{{margin:32px 0 0}}p{{opacity:.7}}</style></head>
<style>.quick-menu{{position:fixed;z-index:10;right:0;top:0;font:700 14px system-ui}}.quick-toggle{{width:76px;height:76px;border:0;border-radius:0 0 0 14px;background:#031f31;color:white;font:700 13px system-ui;opacity:.015;transition:opacity .2s}}.quick-panel{{position:absolute;display:none;right:10px;top:66px;width:230px;padding:10px;border:1px solid #ffffff35;border-radius:12px;background:#031f31ee;box-shadow:0 12px 36px #0008}}.quick-menu:hover .quick-toggle,.quick-menu:focus-within .quick-toggle,.quick-menu.open .quick-toggle{{opacity:.96}}.quick-menu:hover .quick-panel,.quick-menu:focus-within .quick-panel,.quick-menu.open .quick-panel{{display:grid;gap:7px}}.quick-panel button,.quick-panel a{{display:block;width:100%;padding:11px 12px;border:0;border-radius:8px;background:#075d8d;color:white;text-align:left;text-decoration:none;font:700 14px system-ui}}.quick-panel button:hover,.quick-panel a:hover,.quick-panel button:focus,.quick-panel a:focus{{outline:2px solid white;background:#087dbb}}.quick-panel button:disabled{{background:#ff7830;opacity:1}}.quick-status{{min-height:18px;padding:2px 4px;color:white;font:12px system-ui}}</style>
<body>{content}<div class="quick-menu"><button class="quick-toggle" type="button" aria-haspopup="true" aria-expanded="false">Manage</button><div class="quick-panel">{channel_buttons}<a href="/">Open full controller</a><div class="quick-status" aria-live="polite"></div></div></div><script>const revision={int(revision)},screenOutput={output_json},screenLabel={label_json},quickMenu=document.querySelector('.quick-menu'),quickToggle=document.querySelector('.quick-toggle');function setMenu(open){{quickMenu.classList.toggle('open',open);quickToggle.setAttribute('aria-expanded',open?'true':'false');if(open){{const first=[...quickMenu.querySelectorAll('.quick-panel button:not(:disabled),.quick-panel a')][0];if(first)first.focus();}}else quickToggle.blur();}}function toggleMenu(){{setMenu(!quickMenu.classList.contains('open'));}}quickToggle.addEventListener('click',toggleMenu);document.addEventListener('contextmenu',event=>{{event.preventDefault();toggleMenu();}});document.addEventListener('keydown',event=>{{if(event.key==='ContextMenu'||event.key==='Menu'||event.keyCode===93||(event.shiftKey&&event.key==='F10')){{event.preventDefault();toggleMenu();return;}}if(!quickMenu.classList.contains('open'))return;if(event.key==='Escape'){{event.preventDefault();setMenu(false);return;}}if(event.key==='ArrowDown'||event.key==='ArrowUp'){{event.preventDefault();const items=[...quickMenu.querySelectorAll('.quick-panel button:not(:disabled),.quick-panel a')],index=items.indexOf(document.activeElement),step=event.key==='ArrowDown'?1:-1;items[(index+step+items.length)%items.length].focus();}}}});document.querySelectorAll('[data-channel]').forEach(button=>button.addEventListener('click',async()=>{{const status=document.querySelector('.quick-status');status.textContent='Switching…';try{{const response=await fetch('/api/assign',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{output:screenOutput,label:screenLabel,channel:button.dataset.channel,kind:'standby',source:''}})}});if(!response.ok)throw new Error('Could not switch this screen.');location.reload();}}catch(error){{status.textContent=error.message;}}}}));setInterval(async()=>{{try{{const r=await fetch('/api/revision',{{cache:'no-store'}});const d=await r.json();if(d.revision!==revision)location.reload();}}catch(e){{}}}},5000);</script></body></html>""".encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    store: StateStore
    media: MediaStore
    fleet_push: FleetPushQueue

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"{self.address_string()} - {fmt % args}", flush=True)

    def send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.send_bytes(admin_page(), "text/html; charset=utf-8")
            return
        if path == "/sync-settings":
            self.send_bytes(sync_settings_page(), "text/html; charset=utf-8")
            return
        if path == "/api/sync/settings":
            self.send_bytes(json_bytes(load_sync_config(public=True)), "application/json")
            return
        if path == "/api/sync/nodes":
            config = load_sync_config()
            if config.get("mode") == "controller":
                nodes = [master_fleet_node(self.store), *load_fleet_nodes()]
            else:
                try:
                    nodes = master_fleet_nodes(config)
                except (OSError, ValueError, json.JSONDecodeError):
                    nodes = [local_fleet_node(self.store, config)]
            self.send_bytes(json_bytes({"nodes": nodes, "current_hostname": socket.gethostname(), "can_manage": config.get("mode") == "controller"}), "application/json")
            return
        if path == "/api/status":
            storage = shutil.disk_usage(self.media.directory)
            self.send_bytes(json_bytes({"version": VERSION, "sync_mode": load_sync_config().get("mode", "node"), "state": self.store.load(), "outputs": detect_outputs(), "media": self.media.list(), "tv_power": tv_power_status(), "storage": {"total": storage.total, "used": storage.used, "free": storage.free}}), "application/json")
            return
        if path == "/api/revision":
            self.send_bytes(json_bytes({"revision": effective_revision(self.store.load())}), "application/json")
            return
        if path == "/api/tv-power":
            try:
                hostname = parse_qs(urlparse(self.path).query).get("hostname", [""])[0]
                self.send_bytes(json_bytes(fleet_tv_power(hostname)), "application/json")
            except (ValueError, OSError) as error:
                self.send_bytes(json_bytes({"error": str(error)}), "application/json", HTTPStatus.BAD_GATEWAY)
            return
        if path == "/api/schedule/snapshot":
            from tv_power import load_config, schedule_snapshot

            self.send_bytes(json_bytes(schedule_snapshot(load_config(), state_directory())), "application/json")
            return
        if path == "/api/sync/manifest":
            self.send_bytes(json_bytes(self.media.sync_manifest(self.store.load())), "application/json")
            return
        if path.startswith("/api/sync/objects/"):
            self.serve_sync_object(path[len("/api/sync/objects/"):])
            return
        logo_assets = {
            "/assets/ice-and-field-logo-white.svg": ("ice-and-field-logo-white.svg", "image/svg+xml"),
            "/assets/ice-and-field-logo.svg": ("ice-and-field-logo.svg", "image/svg+xml"),
            "/assets/ice-and-field-logo-white.png": ("ice-and-field-logo-white.png", "image/png"),
            "/assets/offline-schedule.js": ("offline-schedule.js", "application/javascript"),
            "/assets/offline-schedule.css": ("offline-schedule.css", "text/css"),
        }
        if path in logo_assets:
            filename, content_type = logo_assets[path]
            asset = Path(__file__).resolve().parent / "assets" / filename
            try:
                self.send_bytes(asset.read_bytes(), content_type)
            except OSError:
                self.send_error(HTTPStatus.NOT_FOUND)
            return
        if path.startswith("/media/"):
            self.serve_media(path[len("/media/"):])
            return
        if path.startswith("/display/"):
            output = unquote(path[len("/display/"):])
            if not OUTPUT_RE.fullmatch(output):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            state = self.store.load()
            if output not in state.get("assignments", {}) and load_sync_config().get("mode") == "node":
                state = self.store.assign(output, "standby", "", output, "video_for_screens")
            assignment = state.get("assignments", {}).get(output, {"kind": "standby", "label": output, "source": ""})
            assignment = self.store.resolve_assignment(state, assignment, output)
            self.send_bytes(display_page(output, assignment, effective_revision(state)), "text/html; charset=utf-8")
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/sync/settings":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 65_536)
                config = save_sync_config(json.loads(self.rfile.read(length).decode("utf-8")))
                (state_directory() / "sync-now").touch()
                self.send_bytes(json_bytes({"ok": True, **config}), "application/json")
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/sync/now":
            (state_directory() / "sync-now").touch()
            self.send_bytes(json_bytes({"ok": True}), "application/json")
            return
        if parsed.path == "/api/sync/push":
            if load_sync_config().get("mode") != "controller":
                self.send_bytes(json_bytes({"ok": False, "error": "Only the master controller can push fleet updates."}), "application/json", HTTPStatus.CONFLICT)
                return
            self.fleet_push.cancel()
            results = request_node_sync(load_fleet_nodes())
            self.send_bytes(json_bytes({"ok": True, "results": results}), "application/json", HTTPStatus.ACCEPTED)
            return
        if parsed.path == "/api/sync/assignment":
            if load_sync_config().get("mode") != "controller":
                self.send_bytes(json_bytes({"ok": False, "error": "Screen assignments can only be changed from the master controller."}), "application/json", HTTPStatus.CONFLICT)
                return
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 4096)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                hostname = str(payload.get("hostname", "")).strip()
                output = str(payload.get("output", "")).strip()
                channel = str(payload.get("channel", "")).strip()
                if not FLEET_NODE_RE.fullmatch(hostname):
                    raise ValueError("Invalid display node.")
                if hostname == socket.gethostname():
                    state = self.store.load()
                    assignment = state.get("assignments", {}).get(output, {})
                    self.store.assign(output, "standby", "", str(assignment.get("label", output)), channel)
                else:
                    node = fleet_node(hostname)
                    if not node:
                        raise ValueError("That playback node is not registered with the master.")
                    request_node_assignment(node, output, channel)
                    update_fleet_screen_assignment(hostname, output, channel)
                self.send_bytes(json_bytes({"ok": True, "hostname": hostname, "output": output, "channel": channel}), "application/json", HTTPStatus.ACCEPTED)
            except (ValueError, TypeError, json.JSONDecodeError, OSError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/sync/takeover":
            if load_sync_config().get("mode") != "controller":
                self.send_bytes(json_bytes({"ok": False, "error": "Temporary takeovers can only be managed from the master controller."}), "application/json", HTTPStatus.CONFLICT)
                return
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 32_768)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                hostname = str(payload.get("hostname", "")).strip()
                output = str(payload.get("output", "")).strip()
                action = str(payload.get("action", "schedule")).strip()
                if not FLEET_NODE_RE.fullmatch(hostname):
                    raise ValueError("Invalid display node.")
                command = {key: payload.get(key) for key in ("action", "output", "kind", "source", "start_at", "end_at")}
                if hostname == socket.gethostname():
                    if action == "cancel":
                        state = self.store.cancel_takeover(output)
                    else:
                        state = self.store.schedule_takeover(output, str(payload.get("kind", "")), str(payload.get("source", "")), int(payload.get("start_at", 0)), int(payload.get("end_at", 0)))
                    revision = state.get("revision", 0)
                else:
                    node = fleet_node(hostname)
                    if not node:
                        raise ValueError("That playback node is not registered with the master.")
                    request_node_takeover(node, command)
                    update_fleet_screen_takeover(hostname, output, {} if action == "cancel" else command)
                    revision = None
                self.send_bytes(json_bytes({"ok": True, "hostname": hostname, "output": output, "revision": revision}), "application/json", HTTPStatus.ACCEPTED)
            except (ValueError, TypeError, json.JSONDecodeError, OSError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/tv-power":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 4096)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                fleet_tv_power(str(payload.get("hostname", "")), str(payload.get("action", "")))
                self.send_bytes(json_bytes({"ok": True}), "application/json", HTTPStatus.ACCEPTED)
            except (ValueError, TypeError, json.JSONDecodeError, OSError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/media/upload":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                filename = parse_qs(parsed.query).get("filename", [""])[0]
                item = self.media.upload(self.rfile, filename, length)
                self.send_bytes(json_bytes({"ok": True, "media": item}), "application/json", HTTPStatus.CREATED)
            except (ValueError, TypeError, OSError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/media/add-slide":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 4096)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                with self.store.lock:
                    found = self.media.get(str(payload.get("id", "")))
                    if not found or found[0].get("kind") != "image":
                        raise ValueError("Image not found.")
                    added = self.store.append_video_slide(dict(found[0], id=str(payload["id"])))
                    deadline = 0
                    if added and load_sync_config().get("mode") == "controller":
                        deadline = self.fleet_push.schedule()
                self.send_bytes(json_bytes({"ok": True, "fleet_push_at": deadline}), "application/json")
            except (ValueError, TypeError, OSError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/media/title":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 4096)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                with self.store.lock:
                    item = self.media.update_title(str(payload.get("id", "")), str(payload.get("title", "")))
                    state = self.store.load()
                    state["revision"] = int(state.get("revision", 0)) + 1
                    self.store.save(state)
                self.send_bytes(json_bytes({"ok": True, "media": item}), "application/json")
            except (ValueError, TypeError, OSError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/media/schedule":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 32_768)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                item = self.media.update_schedule(str(payload.get("id", "")), str(payload.get("start", "")), str(payload.get("end", "")))
                with self.store.lock:
                    state = self.store.load()
                    changed = False
                    for content in state.get("channels", {}).values():
                        if content.get("kind") != "slideshow":
                            continue
                        settings = json.loads(content.get("source", "{}"))
                        content_changed = False
                        for slide in settings.get("slides", []):
                            if isinstance(slide, dict) and slide.get("source") == item["url"]:
                                slide["start"], slide["end"] = item["start"], item["end"]
                                content_changed = changed = True
                        if content_changed:
                            content["source"] = json.dumps(settings, separators=(",", ":"))
                    if changed:
                        state["revision"] = int(state.get("revision", 0)) + 1
                        self.store.save(state)
                self.send_bytes(json_bytes({"ok": True, "media": item, "revision": state.get("revision", 0)}), "application/json")
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/channel":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 32_768)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                state = self.store.save_channel(str(payload.get("channel", "")), str(payload.get("kind", "")), str(payload.get("source", "")))
                self.send_bytes(json_bytes({"ok": True, "revision": state["revision"]}), "application/json")
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if parsed.path != "/api/assign":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            length = min(int(self.headers.get("Content-Length", "0")), 32_768)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            state = self.store.assign(str(payload.get("output", "")), str(payload.get("kind", "")), str(payload.get("source", "")), str(payload.get("label", "")), str(payload.get("channel", "")))
            self.send_bytes(json_bytes({"ok": True, "revision": state["revision"]}), "application/json")
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)

    def do_DELETE(self) -> None:
        path = self.path.split("?", 1)[0]
        if not path.startswith("/api/media/"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        media_id = path[len("/api/media/"):]
        if not MEDIA_ID_RE.fullmatch(media_id):
            self.send_bytes(json_bytes({"ok": False, "error": "Invalid media item."}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        try:
            with self.store.lock:
                self.remove_media(media_id)
        except OSError as error:
            self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.INTERNAL_SERVER_ERROR)

    def remove_media(self, media_id: str) -> None:
        media_url = f"/media/{media_id}"
        state = self.store.load()
        users = [assignment.get("label", output) for output, assignment in state.get("assignments", {}).items() if assignment.get("source") == media_url]
        users.extend(content.get("label", CHANNELS.get(key, key)) for key, content in state.get("channels", {}).items() if content.get("source") == media_url)

        def uses_media(content: dict) -> bool:
            settings = slideshow_settings(content)
            return content.get("source") == media_url or (
                settings is not None and any(slide_source(slide) == media_url for slide in settings["slides"])
            )

        now = int(time.time())
        users.extend(f"temporary takeover on {state.get('assignments', {}).get(output, {}).get('label', output)}" for output, content in state.get("takeovers", {}).items() if isinstance(content, dict) and int(content.get("end_at", 0)) > now and uses_media(content))
        for node in load_fleet_nodes():
            for screen in node.get("screens", []):
                takeover = screen.get("takeover", {}) if isinstance(screen, dict) else {}
                if isinstance(takeover, dict) and int(takeover.get("end_at", 0)) > now and uses_media(takeover):
                    users.append(f"temporary takeover on {screen.get('name', screen.get('output', 'playback screen'))}")
        if users:
            self.send_bytes(json_bytes({"ok": False, "error": f"This file is currently assigned to {', '.join(users)}. Change those screens before removing it."}), "application/json", HTTPStatus.CONFLICT)
            return
        if not self.media.get(media_id):
            self.send_bytes(json_bytes({"ok": False, "error": "Media item not found."}), "application/json", HTTPStatus.NOT_FOUND)
            return
        pruned = self.store.remove_playlist_media(state, media_url)
        state["revision"] = int(state.get("revision", 0)) + 1
        self.store.save(state)
        self.media.delete(media_id)
        deadline = 0
        if load_sync_config().get("mode") == "controller":
            deadline = self.fleet_push.schedule()
        self.send_bytes(json_bytes({"ok": True, "playlist_updated": pruned, "fleet_push_at": deadline}), "application/json")

    def do_HEAD(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/media/"):
            self.serve_media(path[len("/media/"):], head_only=True)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def serve_media(self, media_id: str, head_only: bool = False) -> None:
        found = self.media.get(media_id)
        if not found:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        item, path = found
        size = path.stat().st_size
        start, end, status = 0, max(0, size - 1), HTTPStatus.OK
        range_header = self.headers.get("Range", "")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not match or not size:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            first, last = match.groups()
            if first:
                start = int(first)
                end = int(last) if last else size - 1
            elif last:
                start = max(0, size - int(last))
                end = size - 1
            if start >= size or end < start:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            end = min(end, size - 1)
            status = HTTPStatus.PARTIAL_CONTENT
        length = end - start + 1 if size else 0
        self.send_response(status)
        self.send_header("Content-Type", item["content_type"])
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, max-age=31536000, immutable")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if head_only:
            return
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining:
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def serve_sync_object(self, digest: str) -> None:
        found = self.media.get_by_hash(digest)
        if not found:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        item, path = found
        size = path.stat().st_size
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", item["content_type"])
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "private, max-age=31536000, immutable")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with path.open("rb") as handle:
            shutil.copyfileobj(handle, self.wfile, 1024 * 1024)


class SyncHandler(Handler):
    """Read-only fleet feed, reachable only from localhost or the Tailscale address range."""

    def allowed_client(self) -> bool:
        try:
            address = ipaddress.ip_address(self.client_address[0])
            return address.is_loopback or address in ipaddress.ip_network("100.64.0.0/10")
        except ValueError:
            return False

    def allowed_master_client(self) -> bool:
        master = urlparse(str(load_sync_config().get("primary_manifest_url", ""))).hostname
        return bool(master and self.client_address[0] == master)

    def handle_tv_power(self, write: bool = False) -> None:
        if load_sync_config().get("mode") != "node" or not self.allowed_master_client():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        try:
            result = tv_power_status()
            if write:
                length = min(int(self.headers.get("Content-Length", "0")), 4096)
                payload = json.loads(self.rfile.read(length))
                if not result.get("available"):
                    raise ValueError("HDMI-CEC is unavailable on this node.")
                request_tv_power(str(payload.get("action", "")))
                result = {"ok": True}
            self.send_bytes(json_bytes(result), "application/json", HTTPStatus.ACCEPTED if write else HTTPStatus.OK)
        except (ValueError, TypeError, AttributeError, OSError) as error:
            self.send_bytes(json_bytes({"error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)

    def do_GET(self) -> None:
        if not self.allowed_client():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        path = self.path.split("?", 1)[0]
        if path == "/api/sync/tv-power":
            self.handle_tv_power()
            return
        if path == "/api/sync/manifest":
            self.send_bytes(json_bytes(self.media.sync_manifest(self.store.load())), "application/json")
            return
        if path == "/api/sync/nodes" and load_sync_config().get("mode") == "controller":
            self.send_bytes(json_bytes({"nodes": [master_fleet_node(self.store), *load_fleet_nodes()], "current_hostname": socket.gethostname()}), "application/json")
            return
        if path.startswith("/api/sync/objects/"):
            self.serve_sync_object(path[len("/api/sync/objects/"):])
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self.allowed_client():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        path = self.path.split("?", 1)[0]
        if path == "/api/sync/tv-power":
            self.handle_tv_power(write=True)
            return
        if path == "/api/sync/assignment" and load_sync_config().get("mode") == "node":
            if not self.allowed_master_client():
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 4096)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                output = str(payload.get("output", "")).strip()
                channel = str(payload.get("channel", "")).strip()
                state = self.store.load()
                assignment = state.get("assignments", {}).get(output, {})
                if output not in state.get("assignments", {}):
                    raise ValueError("That screen is not registered on this playback node.")
                updated = self.store.assign(output, "standby", "", str(assignment.get("label", output)), channel)
                self.send_bytes(json_bytes({"ok": True, "revision": updated.get("revision", 0)}), "application/json", HTTPStatus.ACCEPTED)
            except (ValueError, TypeError, json.JSONDecodeError, OSError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if path == "/api/sync/takeover" and load_sync_config().get("mode") == "node":
            if not self.allowed_master_client():
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 32_768)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                output = str(payload.get("output", "")).strip()
                if str(payload.get("action", "schedule")) == "cancel":
                    state = self.store.cancel_takeover(output)
                else:
                    state = self.store.schedule_takeover(output, str(payload.get("kind", "")), str(payload.get("source", "")), int(payload.get("start_at", 0)), int(payload.get("end_at", 0)))
                self.send_bytes(json_bytes({"ok": True, "revision": state.get("revision", 0)}), "application/json", HTTPStatus.ACCEPTED)
            except (ValueError, TypeError, json.JSONDecodeError, OSError) as error:
                self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
            return
        if path == "/api/sync/now" and load_sync_config().get("mode") == "node":
            (state_directory() / "sync-now").touch()
            self.send_bytes(json_bytes({"ok": True}), "application/json", HTTPStatus.ACCEPTED)
            return
        if path != "/api/sync/heartbeat" or load_sync_config().get("mode") != "controller":
            self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)
            return
        try:
            length = min(int(self.headers.get("Content-Length", "0")), 65_536)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            node = record_fleet_node(payload, self.client_address[0])
            self.send_bytes(json_bytes({"ok": True, "node": node}), "application/json")
        except (ValueError, TypeError, json.JSONDecodeError, OSError) as error:
            self.send_bytes(json_bytes({"ok": False, "error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)

    def do_DELETE(self) -> None:
        self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)


class MobileHandler(Handler):
    """Phone editor and administrator endpoints behind Tailscale Serve."""

    admin_reads = {"/controls", "/sync-settings", "/api/sync/settings", "/api/tv-power"}
    admin_writes = {"/api/assign", "/api/channel", "/api/media/schedule", "/api/sync/assignment",
                    "/api/sync/settings", "/api/sync/now", "/api/sync/takeover", "/api/tv-power"}

    def authorize(self, write: bool = False) -> bool:
        try:
            config = json.loads((state_directory() / "mobile-access.json").read_text(encoding="utf-8"))
            admins = config.get("administrators", [])
            editors = config.get("editors", [])
            if not isinstance(admins, list) or not isinstance(editors, list):
                raise ValueError("Invalid mobile access list.")
            privileged = self.command == "DELETE" or urlparse(self.path).path in self.admin_reads | self.admin_writes
            people = admins if privileged else editors + admins
            origin = config["origin"]
            parsed = urlparse(origin)
            login = self.headers.get("Tailscale-User-Login", "").strip().casefold()
            self.mobile_admin = login in {person.strip().casefold() for person in admins if isinstance(person, str)}
            allowed = (
                self.client_address[0] == "127.0.0.1"
                and parsed.scheme == "https"
                and parsed.hostname and parsed.hostname.endswith(".ts.net")
                and origin == f"https://{parsed.hostname}:8443"
                and isinstance(people, list) and login
                and login in {person.strip().casefold() for person in people if isinstance(person, str)}
                and self.headers.get("Host", "").lower() == parsed.netloc
                and (not write or self.headers.get("Origin") == origin)
                and load_sync_config().get("mode") == "controller"
            )
        except (OSError, ValueError, TypeError, KeyError):
            allowed = False
        if not allowed:
            self.send_bytes(json_bytes({"error": "Display content access denied."}), "application/json", HTTPStatus.FORBIDDEN)
        return bool(allowed)

    def do_GET(self) -> None:
        if not self.authorize():
            return
        path = urlparse(self.path).path
        if path == "/":
            page = Path(__file__).with_name("mobile.html")
            controls = b'<a href="/controls">Screen controls</a>' if self.mobile_admin else b""
            self.send_bytes(page.read_bytes().replace(b"<!-- CONTROL_LINK -->", controls), "text/html; charset=utf-8")
        elif path == "/controls":
            self.send_bytes(admin_page("controller"), "text/html; charset=utf-8")
        elif path == "/manifest.webmanifest":
            self.send_bytes(json_bytes({
                "name": "Ice & Field Displays", "short_name": "Displays",
                "start_url": "/", "display": "standalone", "theme_color": "#043c5e",
                "background_color": "#f1f5f8",
                "icons": [{"src": "/assets/ice-and-field-logo-white.svg", "sizes": "any", "type": "image/svg+xml"}],
            }), "application/manifest+json")
        elif path in self.admin_reads or path in {"/api/status", "/api/sync/nodes", "/favicon.ico",
                      "/assets/ice-and-field-logo-white.svg", "/assets/ice-and-field-logo-white.png"} or path.startswith("/media/"):
            super().do_GET()
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self.authorize(write=True):
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/media/remove-slide":
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 4096)
                media_id = json.loads(self.rfile.read(length)).get("id", "")
                if not isinstance(media_id, str) or not MEDIA_ID_RE.fullmatch(media_id):
                    raise ValueError("Invalid image.")
                with self.store.lock:
                    channel = self.store.load()["channels"]["video_for_screens"]
                    settings = slideshow_settings(channel)
                    if settings:
                        slides = [slide for slide in settings["slides"] if slide_source(slide) != f"/media/{media_id}"]
                        if len(slides) != len(settings["slides"]):
                            settings["slides"] = slides
                            self.store.save_channel("video_for_screens", "slideshow" if slides else "standby", json.dumps(settings))
                            self.fleet_push.schedule()
                self.send_bytes(json_bytes({"ok": True}), "application/json")
            except (ValueError, TypeError, AttributeError, OSError) as error:
                self.send_bytes(json_bytes({"error": str(error)}), "application/json", HTTPStatus.BAD_REQUEST)
        elif parsed.path in self.admin_writes or parsed.path in {"/api/media/title", "/api/media/add-slide", "/api/sync/push"}:
            super().do_POST()
        elif parsed.path == "/api/media/upload":
            filename = parse_qs(parsed.query).get("filename", [""])[0]
            if self.mobile_admin or Path(filename).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                super().do_POST()
            else:
                self.send_error(HTTPStatus.BAD_REQUEST, "Choose a PNG, JPEG, or WebP image.")
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_DELETE(self) -> None:
        if self.authorize(write=True):
            super().do_DELETE()

    def do_HEAD(self) -> None:
        if self.authorize():
            super().do_HEAD()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    Handler.store = StateStore(state_directory() / "state.json")
    Handler.media = MediaStore(state_directory() / "media")
    Handler.fleet_push = FleetPushQueue(state_directory() / "media-fleet-push")
    SyncHandler.store = Handler.store
    SyncHandler.media = Handler.media
    sync_server = ThreadingHTTPServer(("0.0.0.0", 8788), SyncHandler)
    threading.Thread(target=sync_server.serve_forever, name="fleet-sync-feed", daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    if (state_directory() / "mobile-access.json").is_file():
        mobile_server = ThreadingHTTPServer(("127.0.0.1", 8789), MobileHandler)
        threading.Thread(target=mobile_server.serve_forever, name="mobile-content", daemon=True).start()
    threading.Thread(target=Handler.fleet_push.run, name="media-fleet-push", daemon=True).start()
    print(f"{APP_NAME} {VERSION} listening on http://{args.host}:{args.port}; private fleet feed on port 8788", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
