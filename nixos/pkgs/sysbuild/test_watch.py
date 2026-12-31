"""Tests for the watch's checks (smartctl faked)."""

import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import watch  # noqa: E402


def fake_smartctl(devices):
    def run(cmd, env=None, timeout=60):
        if "--scan" in cmd:
            out = {"devices": [{"name": d} for d in devices]}
        else:
            out = devices[cmd[-1]]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")
    return run


class Drives(unittest.TestCase):
    def setUp(self):
        self.real = watch._run

    def tearDown(self):
        watch._run = self.real

    def test_healthy(self):
        watch._run = fake_smartctl({"/dev/nvme0": {"model_name": "NVMe A", "smart_status": {"passed": True},
                                                   "nvme_smart_health_information_log": {"critical_warning": 0, "media_errors": 0}}})
        self.assertEqual(watch.drives(), (True, "1 drive(s) healthy"))

    def test_problems(self):
        watch._run = fake_smartctl({
            "/dev/nvme0": {"model_name": "NVMe A", "smart_status": {"passed": True},
                           "nvme_smart_health_information_log": {"critical_warning": 0, "media_errors": 3}},
            "/dev/sda": {"model_name": "HDD B", "smart_status": {"passed": False},
                         "ata_smart_attributes": {"table": [{"id": 197, "name": "Current_Pending_Sector", "raw": {"value": 8}}]}}})
        ok, detail = watch.drives()
        self.assertFalse(ok)
        for want in ("NVMe A: 3 media errors", "HDD B: SMART health check FAILED", "HDD B: 8 current pending sector"):
            self.assertIn(want, detail)


class Others(unittest.TestCase):
    def test_disk_and_unknown(self):
        ok, detail = watch.disk_root()
        self.assertIn("free", detail)
        self.assertEqual(watch.run_check("nope", "x", "/home/x", {}), (True, "unknown check"))

    def test_ssd_not_mounted(self):
        old = watch.SSD
        watch.SSD = "/nonexistent-mount"
        try:
            ok, detail = watch.ssd()
        finally:
            watch.SSD = old
        self.assertFalse(ok)
        self.assertIn("not mounted", detail)


if __name__ == "__main__":
    unittest.main()
