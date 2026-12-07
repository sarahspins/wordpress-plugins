#!/usr/bin/env python3
"""Recover display-node networking without making playback depend on it."""

from __future__ import annotations

import fcntl
import json
import re
import socket
import subprocess
import time
from pathlib import Path


STATE_PATH = Path("/run/ice-field-display-connectivity-watchdog.json")
REBOOT_OPT_IN = Path("/etc/ice-field-display/wifi-reboot-enabled")
REBOOT_LATCH = Path("/var/lib/ice-field-display/wifi-reboot-attempted")
WIFI_REBOOT_FAILURES = 6
WIFI_REBOOT_COOLDOWN_SECONDS = 3600
DISPLAY_HOST_PREFIX = "ice-and-field-display-"
MAX_PEER_PROBES = 4
# Used only when Tailscale's own peer list names no other display, for example
# on a node whose coordination data has not loaded yet.
FALLBACK_DISPLAY_PEERS = {
    "ice-and-field-display-01": "100.112.216.40",
    "ice-and-field-display-02": "100.73.25.2",
    "ice-and-field-display-03": "100.65.185.108",
}


def run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)


def default_gateway() -> str:
    result = run(["ip", "route", "show", "default"])
    match = re.search(r"\bvia\s+(\S+)", result.stdout)
    return match.group(1) if match else ""


def gateway_online(gateway: str) -> bool:
    return bool(gateway) and run(["ping", "-c", "1", "-W", "3", gateway]).returncode == 0


def tailscale_online(hostname: str | None = None) -> bool:
    result = run(["tailscale", "status", "--json"])
    if result.returncode != 0:
        return False
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return False
    if payload.get("BackendState") != "Running" or not payload.get("Self", {}).get("Online"):
        return False

    # Tailscale can retain a stale local "Online" state after Wi-Fi briefly
    # disconnects even though no other tailnet device can reach this node.
    # Require one real peer response before considering the overlay healthy.
    probes = display_peer_addresses(payload, hostname or socket.gethostname())
    return any(
        run(["tailscale", "ping", "-c", "1", "--timeout", "5s", address]).returncode == 0
        for address in probes
    )


def display_peer_addresses(status: dict, local_hostname: str) -> list[str]:
    """Other display nodes from Tailscale's peer list, reported-online first.

    Reading the tailnet's own list means newly cloned displays are probed
    without editing this file, and the check no longer depends on 01-03 alone.
    """
    peers = status.get("Peer") if isinstance(status.get("Peer"), dict) else {}
    found = []
    for peer in peers.values():
        if not isinstance(peer, dict):
            continue
        name = str(peer.get("HostName", "")).lower()
        if not name.startswith(DISPLAY_HOST_PREFIX) or name == local_hostname.lower():
            continue
        addresses = [str(item) for item in peer.get("TailscaleIPs", []) or [] if "." in str(item)]
        if addresses:
            found.append((not peer.get("Online", False), name, addresses[0]))
    if found:
        return [address for _offline, _name, address in sorted(found)][:MAX_PEER_PROBES]
    return [address for name, address in FALLBACK_DISPLAY_PEERS.items() if name != local_hostname]


def load_state(path: Path = STATE_PATH) -> dict[str, int]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {
            "network_failures": int(payload.get("network_failures", 0)),
            "tailscale_failures": int(payload.get("tailscale_failures", 0)),
            "wifi_failures": int(payload.get("wifi_failures", 0)),
        }
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {"network_failures": 0, "tailscale_failures": 0, "wifi_failures": 0}


def save_state(state: dict[str, int], path: Path = STATE_PATH) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)


def recover_network(failures: int) -> None:
    if failures in (1, 2) or failures % 5 == 0:
        log_wireless_status()
    if failures == 2 or failures % 5 == 0:
        print(f"Gateway unavailable for {failures} checks; restarting NetworkManager.", flush=True)
        run(["systemctl", "restart", "NetworkManager.service"])
        run(["nmcli", "device", "connect", "wlan0"])


def log_wireless_status() -> None:
    """Capture lightweight Wi-Fi diagnostics before attempting a reset."""
    try:
        if not Path("/sys/class/net/wlan0").exists():
            print("Wi-Fi diagnostic: wlan0 is missing.", flush=True)
            return
        device = run(["nmcli", "-g", "GENERAL.STATE,IP4.ADDRESS", "device", "show", "wlan0"])
        lines = device.stdout.splitlines()
        state = lines[0] if device.returncode == 0 and lines else "unknown"
        has_address = device.returncode == 0 and any(line.strip() and line.strip() != "--" for line in lines[1:])
        scan = run(["nmcli", "-t", "-f", "SSID", "device", "wifi", "list", "ifname", "wlan0", "--rescan", "no"])
        networks = str(len({line for line in scan.stdout.splitlines() if line and line != "--"})) if scan.returncode == 0 else "unknown"
        print(f"Wi-Fi diagnostic: wlan0 state={state}; IPv4 assigned={has_address}; cached visible SSIDs={networks}.", flush=True)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"Wi-Fi diagnostic unavailable: {type(error).__name__}.", flush=True)


def recover_tailscale(failures: int) -> None:
    if failures == 2 or failures % 5 == 0:
        print(f"Tailscale unavailable for {failures} checks; restarting tailscaled.", flush=True)
        run(["systemctl", "restart", "tailscaled.service"])


def wifi_needs_reboot() -> bool:
    """Only count a Wi-Fi failure while the radio is meant to be on."""
    try:
        radio = run(["nmcli", "radio", "wifi"])
        if radio.returncode or radio.stdout.strip() != "enabled":
            return False
        device = run(["nmcli", "-g", "GENERAL.STATE", "device", "show", "wlan0"])
        if device.returncode:
            return not Path("/sys/class/net/wlan0").exists()
        match = re.match(r"^(\d+)\b", device.stdout.strip())
        # NetworkManager cycles through these states while retrying an SSID.
        # An in-progress retry is still disconnected and must not clear the count.
        return bool(match and int(match.group(1)) in (20, 30, 40, 50, 60, 70, 80, 90, 120))
    except (OSError, subprocess.TimeoutExpired):
        return False


def request_wifi_reboot(latch: Path = REBOOT_LATCH) -> None:
    try:
        latch.parent.mkdir(parents=True, exist_ok=True)
        with latch.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if latch.exists():
                elapsed = time.time() - latch.stat().st_mtime
                if elapsed < 0:
                    # The clock moved backwards (no RTC and no network time).
                    # Restart the cooldown from the current clock rather than
                    # blocking every future reboot or allowing one immediately.
                    latch.touch()
                    return
                if elapsed < WIFI_REBOOT_COOLDOWN_SECONDS:
                    return
            latch.touch()
    except OSError as error:
        print(f"Wi-Fi reboot skipped: could not save reboot guard ({error}).", flush=True)
        return
    print("Wi-Fi still unavailable after recovery attempts; requesting reboot (one-hour cooldown).", flush=True)
    result = run(["systemctl", "--no-block", "reboot"])
    if result.returncode:
        print(f"Wi-Fi recovery reboot request failed ({result.returncode}).", flush=True)


def main() -> None:
    state = load_state()
    gateway = default_gateway()
    if not gateway_online(gateway):
        state["network_failures"] += 1
        state["tailscale_failures"] = 0
        reboot_enabled = REBOOT_OPT_IN.is_file()
        state["wifi_failures"] = state["wifi_failures"] + 1 if reboot_enabled and wifi_needs_reboot() else 0
        save_state(state)
        if reboot_enabled and state["wifi_failures"]:
            print(f"Wi-Fi reboot eligibility: {state['wifi_failures']} consecutive failed checks.", flush=True)
        recover_network(state["network_failures"])
        if state["wifi_failures"] >= WIFI_REBOOT_FAILURES:
            request_wifi_reboot()
        return

    state["network_failures"] = 0
    state["wifi_failures"] = 0
    if tailscale_online():
        state["tailscale_failures"] = 0
    else:
        state["tailscale_failures"] += 1
        recover_tailscale(state["tailscale_failures"])
    save_state(state)


if __name__ == "__main__":
    main()
