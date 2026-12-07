import hashlib
import io
import json
import os
import subprocess
import time
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from controller import MediaStore, StateStore
from fleet_sync import apply_manifest, heartbeat_url, prune_retired_media, publish_fleet_status, slideshow_feed_url, sync_wordpress_slideshow


class FleetSyncTests(unittest.TestCase):
    def test_heartbeat_uses_master_private_feed(self):
        self.assertEqual(
            "http://100.112.216.40:8788/api/sync/heartbeat",
            heartbeat_url("http://100.112.216.40:8788/api/sync/manifest"),
        )
    def test_manifest_updates_channels_but_preserves_assignments(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = StateStore(root / "state.json")
            media = MediaStore(root / "media")
            store.assign("HDMI-1", "standby", "", "Lobby", "schedule")
            manifest = {
                "schema": 1,
                "revision": 22,
                "channels": store.load()["channels"] | {
                    "schedule": {"label": "Schedule", "kind": "web", "source": "https://example.com/tv/"}
                },
                "media": [],
            }
            changed = apply_manifest("https://example.com/manifest", manifest, store, media)
            state = store.load()
            self.assertTrue(changed)
            self.assertEqual("Lobby", state["assignments"]["HDMI-1"]["label"])
            self.assertEqual("https://example.com/tv/", state["channels"]["schedule"]["source"])
            self.assertEqual(22, state["last_sync"]["revision"])

    def test_takeover_saved_during_media_download_survives_sync(self):
        """The controller can save while the sync service is still downloading."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = StateStore(root / "state.json")
            media = MediaStore(root / "media")
            store.assign("HDMI-1", "standby", "", "Lobby", "schedule")
            payload = b"\x89PNG\r\n\x1a\ntakeover"
            digest = hashlib.sha256(payload).hexdigest()
            media_id = "a" * 32
            manifest = {
                "schema": 1, "revision": 40, "channels": store.load()["channels"],
                "media": [{"id": media_id, "file": f"{digest}.png", "sha256": digest, "size": len(payload),
                           "name": "slide.png", "kind": "image", "content_type": "image/png"}],
            }

            def slow_download(_url, destination, _digest, _size):
                destination.write_bytes(payload)
                # A separate controller process saves a takeover mid-download.
                controller_store = StateStore(root / "state.json")
                now = int(time.time())
                controller_store.schedule_takeover("HDMI-1", "image", f"/media/{media_id}", now, now + 600)

            with patch("fleet_sync.download_verified", side_effect=slow_download):
                apply_manifest("http://100.1.2.3:8788/api/sync/manifest", manifest, store, media)
            state = store.load()
            self.assertIn("HDMI-1", state["takeovers"])
            self.assertEqual(40, state["last_sync"]["revision"])
            self.assertIsNotNone(media.get(media_id))

    def test_state_lock_is_shared_between_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = StateStore(root / "state.json")
            holder = subprocess.Popen(
                [sys.executable, "-c",
                 "import sys, time; sys.path.insert(0, sys.argv[1]);"
                 "from controller import StateStore; from pathlib import Path;"
                 "s = StateStore(Path(sys.argv[2]));"
                 "s.lock.__enter__(); print('locked', flush=True); time.sleep(0.6)",
                 str(Path(__file__).resolve().parents[1]), str(root / "state.json")],
                stdout=subprocess.PIPE, text=True,
            )
            try:
                self.assertEqual("locked", holder.stdout.readline().strip())
                started = time.monotonic()
                with store.lock:
                    waited = time.monotonic() - started
                self.assertGreater(waited, 0.3)
            finally:
                holder.wait(timeout=5)
                holder.stdout.close()

    def test_retired_media_is_pruned_after_thirty_days(self):
        with tempfile.TemporaryDirectory() as directory:
            retired = Path(directory)
            old, recent = retired / "old.png", retired / "recent.png"
            old.write_bytes(b"x")
            recent.write_bytes(b"y")
            expired = time.time() - 31 * 86_400
            os.utime(old, (expired, expired))
            self.assertEqual(1, prune_retired_media(retired))
            self.assertFalse(old.exists())
            self.assertTrue(recent.exists())

    def test_controller_manifest_uses_checksum_object_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = StateStore(root / "state.json")
            media = MediaStore(root / "media")
            payload = b"\x89PNG\r\n\x1a\ncontent"
            item = media.upload(io.BytesIO(payload), "slide.png", len(payload))
            manifest = media.sync_manifest(store.load())
            self.assertEqual(hashlib.sha256(payload).hexdigest() + ".png", manifest["media"][0]["file"])
            self.assertEqual(item["id"], manifest["media"][0]["id"])

    def test_wordpress_slideshow_becomes_local_channel_and_skips_same_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = StateStore(root / "state.json")
            media = MediaStore(root / "media")
            payload = b"\x89PNG\r\n\x1a\ncontent"
            item = media.upload(io.BytesIO(payload), "slide.png", len(payload))
            config = {
                "cloud_api_base": "https://shows.example/wp-json/ice-field-display-cloud/v1",
                "cloud_username": "display",
                "cloud_application_password": "secret",
            }
            feed = {
                "schema": 1,
                "revision": "12345",
                "seconds": 7,
                "slides": [{"url": "https://shows.example/slide.png", "starts_at": "2026-11-25T06:00", "expires_at": "2026-12-01T09:15"}],
            }
            with patch("fleet_sync.fetch_authenticated_json", return_value=feed), patch(
                "fleet_sync.import_slideshow_image", return_value=item
            ) as importer:
                self.assertTrue(sync_wordpress_slideshow(config, store, media))
                self.assertFalse(sync_wordpress_slideshow(config, store, media))
            channel = store.load()["channels"]["video_for_screens"]
            settings = json.loads(channel["source"])
            self.assertEqual("slideshow", channel["kind"])
            self.assertEqual(7, settings["seconds"])
            self.assertEqual("2026-11-25T06:00", settings["slides"][0]["start"])
            self.assertEqual("2026-12-01T09:15", settings["slides"][0]["end"])
            self.assertEqual(f"/media/{item['id']}", settings["slides"][0]["source"])
            importer.assert_called_once()

    def test_slideshow_feed_uses_cloud_api_base(self):
        self.assertEqual(
            "https://shows.example/api/slideshow",
            slideshow_feed_url({"cloud_api_base": "https://shows.example/api/"}),
        )

    def test_controller_publishes_compact_fleet_status(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory) / "state.json")
            config = {
                "cloud_api_base": "https://shows.example/api",
                "cloud_username": "display",
                "cloud_application_password": "secret",
                "primary_manifest_url": "http://100.1.2.3:8788/api/sync/manifest",
            }
            master = {"hostname": "ice-and-field-display-01", "role": "master", "last_updated": 1, "screens": []}
            node = {"hostname": "ice-and-field-display-02", "role": "node", "last_updated": 2, "screens": [{"name": "Lobby", "channel": "schedule"}]}
            with patch("fleet_sync.master_fleet_node", return_value=master), patch(
                "fleet_sync.load_fleet_nodes", return_value=[node]
            ), patch("fleet_sync.urlopen") as opener:
                opener.return_value.__enter__.return_value.status = 201
                publish_fleet_status(config, store)
            request = opener.call_args.args[0]
            payload = json.loads(request.data.decode())
            self.assertEqual("https://shows.example/api/fleet", request.full_url)
            self.assertEqual(2, len(payload["nodes"]))
            self.assertEqual("Lobby", payload["nodes"][1]["screens"][0]["name"])


if __name__ == "__main__":
    unittest.main()
