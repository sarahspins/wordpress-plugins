import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import connectivity_watchdog as watchdog


class ConnectivityWatchdogTests(unittest.TestCase):
    def test_wifi_reconnect_attempts_are_still_eligible_for_recovery(self):
        for state, eligible in ((30, True), (50, True), (70, True), (100, False)):
            with self.subTest(state=state), patch.object(watchdog, "run") as run:
                run.side_effect = [
                    unittest.mock.Mock(returncode=0, stdout="enabled\n"),
                    unittest.mock.Mock(returncode=0, stdout=f"{state} (test)\n"),
                ]
                self.assertEqual(eligible, watchdog.wifi_needs_reboot())

    def test_manually_disabled_wifi_does_not_qualify_for_reboot(self):
        with patch.object(watchdog, "run") as run:
            run.return_value = unittest.mock.Mock(returncode=0, stdout="disabled\n")
            self.assertFalse(watchdog.wifi_needs_reboot())
            run.assert_called_once()

    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            watchdog.save_state({"network_failures": 2, "tailscale_failures": 3}, path)
            self.assertEqual(
                {"network_failures": 2, "tailscale_failures": 3, "wifi_failures": 0},
                watchdog.load_state(path),
            )

    def test_wifi_reboot_cooldown_persists_and_expires(self):
        with tempfile.TemporaryDirectory() as directory:
            latch = Path(directory) / "attempted"
            with patch.object(watchdog, "run") as run:
                run.return_value.returncode = 0
                watchdog.request_wifi_reboot(latch)
                watchdog.request_wifi_reboot(latch)
                run.assert_called_once_with(["systemctl", "--no-block", "reboot"])
                expired = time.time() - 3601
                os.utime(latch, (expired, expired))
                watchdog.request_wifi_reboot(latch)
                watchdog.request_wifi_reboot(latch)
                self.assertEqual(2, run.call_count)

    def test_tailscale_requires_running_and_online(self):
        with patch("connectivity_watchdog.run") as run:
            status = unittest.mock.Mock(
                returncode=0,
                stdout=json.dumps({"BackendState": "Running", "Self": {"Online": True}}),
            )
            failed_ping = unittest.mock.Mock(returncode=1, stdout="")
            successful_ping = unittest.mock.Mock(returncode=0, stdout="")
            run.side_effect = [status, failed_ping, successful_ping]
            self.assertTrue(watchdog.tailscale_online("ice-and-field-display-03"))

    def test_tailscale_rejects_stale_online_self_status(self):
        with patch("connectivity_watchdog.run") as run:
            status = unittest.mock.Mock(
                returncode=0,
                stdout=json.dumps({"BackendState": "Running", "Self": {"Online": True}}),
            )
            failed_ping = unittest.mock.Mock(returncode=1, stdout="")
            run.side_effect = [status, failed_ping, failed_ping]
            self.assertFalse(watchdog.tailscale_online("ice-and-field-display-03"))

    def test_peer_list_prefers_online_display_nodes(self):
        status = {"Peer": {
            "a": {"HostName": "ice-and-field-display-07", "TailscaleIPs": ["100.1.1.7", "fd7a::7"], "Online": False},
            "b": {"HostName": "ice-and-field-display-06", "TailscaleIPs": ["100.1.1.6"], "Online": True},
            "c": {"HostName": "sarahs-macbook", "TailscaleIPs": ["100.1.1.9"], "Online": True},
            "d": {"HostName": "ice-and-field-display-05", "TailscaleIPs": ["100.1.1.5"], "Online": True},
        }}
        self.assertEqual(
            ["100.1.1.6", "100.1.1.7"],
            watchdog.display_peer_addresses(status, "ice-and-field-display-05"),
        )

    def test_peer_list_falls_back_when_tailnet_lists_no_displays(self):
        self.assertEqual(
            ["100.112.216.40", "100.65.185.108"],
            watchdog.display_peer_addresses({"Peer": {}}, "ice-and-field-display-02"),
        )

    def test_backwards_clock_restarts_cooldown_without_rebooting(self):
        with tempfile.TemporaryDirectory() as directory:
            latch = Path(directory) / "attempted"
            latch.touch()
            future = time.time() + 86_400
            os.utime(latch, (future, future))
            with patch.object(watchdog, "run") as run:
                watchdog.request_wifi_reboot(latch)
                run.assert_not_called()
            self.assertLess(latch.stat().st_mtime, future)

    def test_tailscale_rejects_offline_self_status_without_peer_probe(self):
        with patch("connectivity_watchdog.run") as run:
            run.return_value = unittest.mock.Mock(
                returncode=0,
                stdout=json.dumps({"BackendState": "Running", "Self": {"Online": False}}),
            )
            self.assertFalse(watchdog.tailscale_online("ice-and-field-display-03"))
            self.assertEqual(1, run.call_count)

    def test_network_recovery_waits_for_two_failures(self):
        with patch("connectivity_watchdog.log_wireless_status"), patch("connectivity_watchdog.run") as run:
            watchdog.recover_network(1)
            run.assert_not_called()
            watchdog.recover_network(2)
            self.assertEqual(2, run.call_count)
            self.assertEqual(
                ["systemctl", "restart", "NetworkManager.service"],
                run.call_args_list[0].args[0],
            )

    def test_tailscale_recovery_restarts_service(self):
        with patch("connectivity_watchdog.run") as run:
            watchdog.recover_tailscale(2)
            run.assert_called_once_with(["systemctl", "restart", "tailscaled.service"])


if __name__ == "__main__":
    unittest.main()
