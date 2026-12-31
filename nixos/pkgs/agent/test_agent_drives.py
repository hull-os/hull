"""agent_drives: drives, mount / unmount and partition plans as cards (python3 -m unittest test_agent_drives)."""
import unittest
from unittest import mock

import agent_drives as a

G = 1024 ** 3
DISKS = [
    {"name": "sda", "path": "/dev/sda", "size": 2000 * G, "model": "ST2000DM008 ", "tran": "sata", "rm": False, "system": False, "parts": [
        {"name": "sda1", "path": "/dev/sda1", "size": 1300 * G, "fstype": "ext4", "label": "BACKUP", "mounts": ["/mnt/backup"]},
        {"name": "sda2", "path": "/dev/sda2", "size": 700 * G, "fstype": "ext4", "label": None, "mounts": []}]},
    {"name": "nvme0n1", "path": "/dev/nvme0n1", "size": 512 * G, "model": "XPG", "tran": "nvme", "rm": False, "system": True, "parts": [
        {"name": "nvme0n1p1", "path": "/dev/nvme0n1p1", "size": G, "fstype": "vfat", "label": "EFI", "mounts": ["/boot"]}]},
    {"name": "loop0", "path": "/dev/loop0", "size": G, "parts": []},
]
REPORT = """/dev/sda  ST2000DM008-2FR102  (2000 GB)
  health      good
  temperature 32 °C
  powered on  9,349 h (1.1 years)

/dev/nvme0  XPG GAMMIX S11 Pro  (512 GB)
  health      FAILING_NOW
  wear        10% used, spare 100%, 128 unsafe shutdowns
"""


class Drives(unittest.TestCase):
    def test_which_calls(self):
        self.assertEqual(a.listing("sys-disks", []), "disks")
        self.assertEqual(a.listing("sys-mount", []), "disks")
        self.assertEqual(a.listing("ui-drives", []), "health")
        self.assertIsNone(a.listing("ui-drives", ["--check"]))
        self.assertEqual(a.action("sys-mount", ["mount", "/dev/sdb1"]), "mount")
        self.assertIsNone(a.action("sys-mount", ["list"]))

    def test_health_from_the_report(self):
        h = a.health(REPORT)
        self.assertEqual(h["/dev/sda"], ("good", ["32 °C", "1.1 years on"]))
        self.assertEqual(h["/dev/nvme0"][0], "bad")

    def test_the_card(self):
        with mock.patch.object(a, "used", return_value=400 * G):
            c = a.drives_card(DISKS, "d", a.health(REPORT))
        self.assertEqual([d["name"] for d in c["drives"]], ["sda", "nvme0n1"])   # no loop devices
        sda, nvme = c["drives"]
        self.assertEqual((sda["model"], sda["health"], sda["healthNote"]), ("ST2000DM008", "good", "32 °C · 1.1 years on"))
        self.assertEqual(sda["parts"][0]["used"], 400 * G)
        self.assertNotIn("used", sda["parts"][1])   # not mounted
        self.assertEqual((nvme["system"], nvme["health"]), (True, "bad"))   # /dev/nvme0's report is /dev/nvme0n1's
        self.assertIn("/dev/sda1 BACKUP ext4 1300G used 400G of 1300G (31% full) → /mnt/backup", a.line(c))

    def test_mount_holds_its_disk(self):
        with mock.patch.object(a, "used", return_value=None):
            c = a.mount_card("mount", ["mount", "/dev/sda1"], True, "Mounted /dev/sda1 at /mnt/backup.", "c", "i", DISKS)
        self.assertEqual((c["doneLabel"], c["card"]["focus"], [d["name"] for d in c["card"]["drives"]]),
                         ("Mounted BACKUP at /mnt/backup", "/dev/sda1", ["sda"]))
        f = a.mount_card("unmount", ["unmount", "/dev/sda1"], False, "target is busy", "c", "i", DISKS)
        self.assertEqual((f["state"], f["failedLabel"]), ("failed", "Couldn't unmount /dev/sda1"))
        self.assertNotIn("card", f)

    def test_partition_and_format_plans(self):
        p = a.layout("sys-partition", ["/dev/sda", "--table", "gpt", "--part", "500G:linux:one", "--part", "rest:data:two"], DISKS)
        self.assertTrue(all(x["erased"] for x in p["before"]["parts"]))
        self.assertEqual([(x["name"], x["size"], x["fs"]) for x in p["after"]["parts"]], [("one", 500 * G, "linux"), ("two", 1500 * G, "data")])
        f = a.layout("sys-format", ["/dev/sda2", "--fs", "vfat", "--label", "STICK"], DISKS)
        self.assertEqual([x.get("erased", False) for x in f["before"]["parts"]], [False, True])
        self.assertEqual(f["after"]["parts"][1], {"name": "STICK", "size": 700 * G, "fs": "vfat", "isNew": True})
        self.assertIsNone(a.layout("sys-format", ["/dev/nope", "--fs", "ext4"], DISKS))
        self.assertIsNone(a.layout("sys-mount", ["mount", "/dev/sda1"], DISKS))


class InATurn(unittest.TestCase):
    def test_sys_disks_becomes_a_drives_card(self):
        import asyncio
        import test_agent
        t = test_agent.Base()
        t.setUp()
        a_ = t.agent(("Let me look.", [test_agent.run("run_tool", "sys-disks")]), ("Two drives.", []))
        with mock.patch.object(a, "disks", return_value=DISKS), mock.patch.object(a, "used", return_value=None):
            conv = asyncio.run(a_.send("what drives do I have?", t.emit))
        kinds = [c["kind"] for c in conv["shown"][-1]["cards"]]
        self.assertEqual(kinds, ["drives"])
        heard = [m for m in conv["llm"] if m.get("role") == "tool"][-1]["content"]
        self.assertTrue(heard.startswith("SHOWN"))
        t.doCleanups()


if __name__ == "__main__":
    unittest.main()
