#!/usr/bin/env python3
"""Interactive fleet/cloud configuration for the master display controller."""

from __future__ import annotations

import getpass
import json

from controller import SYNC_DEFAULTS, state_directory, write_json_atomic


def main() -> None:
    path = state_directory() / "sync.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        config = {}
    print("Ice & Field display cloud setup")
    print("The application password stays on this controller and is not shown while typing.")
    current_user = str(config.get("cloud_username", ""))
    username = input(f"WordPress username [{current_user}]: ").strip() or current_user
    password = getpass.getpass("WordPress application password (leave blank to keep saved): ").strip()
    if not username:
        raise SystemExit("A WordPress username is required.")
    if not password and not config.get("cloud_application_password"):
        raise SystemExit("An application password is required for the first setup.")
    config.update({
        "mode": "controller",
        "interval_seconds": 300,
        "primary_manifest_url": config.get("primary_manifest_url") or SYNC_DEFAULTS["primary_manifest_url"],
        "cloud_manifest_url": config.get("cloud_manifest_url") or SYNC_DEFAULTS["cloud_manifest_url"],
        "cloud_api_base": config.get("cloud_api_base") or SYNC_DEFAULTS["cloud_api_base"],
        "cloud_username": username,
        "cloud_application_password": password or config.get("cloud_application_password", ""),
    })
    write_json_atomic(path, config, indent=2, mode=0o600)
    (state_directory() / "sync-now").touch()
    print("Saved. The first WordPress cloud backup has been requested.")


if __name__ == "__main__":
    main()
