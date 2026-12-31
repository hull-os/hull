"""Tests for the sys-* commands: the safety rules (system disk, mounted, partition vs disk), plans, and real runs on
disk image files (no root, nothing real touched). A made-up lsblk stands in for the drives.
Run: python3 -m unittest test_sysadmin (in nixos/pkgs/sysadmin)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent

DRIVES = {"blockdevices": [
    {"name": "nvme0n1", "path": "/dev/nvme0n1", "size": 512 * 2**30, "type": "disk", "model": "SYS", "tran": "nvme", "rm": False,
     "mountpoints": [], "children": [
         {"name": "nvme0n1p1", "path": "/dev/nvme0n1p1", "size": 2**29, "type": "part", "fstype": "vfat", "mountpoints": ["/boot"]},
         {"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "size": 400 * 2**30, "type": "part", "fstype": "ext4", "mountpoints": ["/", "/nix/store"]},
         {"name": "nvme0n1p3", "path": "/dev/nvme0n1p3", "size": 100 * 2**30, "type": "part", "fstype": "ntfs", "mountpoints": []}]},
    {"name": "sda", "path": "/dev/sda", "size": 2000 * 2**30, "type": "disk", "model": "BACKUP", "tran": "sata", "rm": False,
     "mountpoints": [], "children": [
         {"name": "sda1", "path": "/dev/sda1", "size": 1500 * 2**30, "type": "part", "fstype": "ext4", "label": "BACKUP", "mountpoints": ["/mnt/backup"]},
         {"name": "sda2", "path": "/dev/sda2", "size": 500 * 2**30, "type": "part", "fstype": "ext4", "mountpoints": []}]},
    {"name": "sdb", "path": "/dev/sdb", "size": 64 * 2**30, "type": "disk", "model": "STICK", "tran": "usb", "rm": True,
     "mountpoints": [], "children": [
         {"name": "sdb1", "path": "/dev/sdb1", "size": 64 * 2**30, "type": "part", "fstype": "exfat", "label": "OLD", "mountpoints": []}]},
    {"name": "zram0", "path": "/dev/zram0", "size": 2**34, "type": "disk", "mountpoints": ["[SWAP]"]},
]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        fake = self.tmp / "lsblk.json"
        fake.write_text(json.dumps(DRIVES))
        self.env = {**os.environ, "SYSADMIN_LSBLK_JSON": str(fake)}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_(self, cmd, *args, real=False):
        env = dict(self.env)
        if real:
            env.pop("SYSADMIN_LSBLK_JSON")
        r = subprocess.run([sys.executable, str(HERE / cmd), *map(str, args)], capture_output=True, text=True, env=env, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def refused(self, cmd, *args, why):
        code, out, err = self.run_(cmd, *args)
        self.assertEqual(code, 2, f"{cmd} {args}: {out}{err}")
        self.assertIn(why, err)
        self.assertNotIn("+ ", out)  # nothing ran


class Rules(Base):
    def test_system_disk_never(self):
        self.refused("sys-partition", "--dry-run", "/dev/nvme0n1", "--table", "gpt", "--part", "rest:linux", why="running system")
        self.refused("sys-format", "--dry-run", "/dev/nvme0n1p3", "--fs", "ext4", why="disk the system runs from")
        self.refused("sys-format", "/dev/nvme0n1p3", "--fs", "ext4", why="disk the system runs from")

    def test_mounted_never(self):
        self.refused("sys-partition", "--dry-run", "/dev/sda", "--table", "gpt", "--part", "rest:linux", why="mounted")
        self.refused("sys-format", "--dry-run", "/dev/sda1", "--fs", "ext4", why="mounted (/mnt/backup)")  # the bug found 2026-12-18
        self.refused("sys-format", "/dev/sda", "--fs", "ext4", why="mounted")

    def test_a_partition_isnt_a_disk(self):
        self.refused("sys-partition", "--dry-run", "/dev/sdb1", "--table", "gpt", "--part", "rest:linux", why="is a partition")
        self.refused("sys-partition", "--dry-run", "/dev/nope", "--table", "gpt", "--part", "rest:linux", why="isn't a disk")

    def test_plans_for_a_spare_disk(self):
        code, out, _ = self.run_("sys-partition", "--dry-run", "/dev/sdb", "--table", "gpt", "--part", "8G:data:shared", "--part", "rest:linux")
        self.assertEqual(code, 0)
        for bit in ("STICK", "now: sdb1", '"OLD"', "ERASES everything on /dev/sdb", 'size=8192MiB, type=EBD0A0A2', "type=L", "dry run: nothing changed"):
            self.assertIn(bit, out)
        code, out, _ = self.run_("sys-format", "--dry-run", "/dev/sda2", "--fs", "vfat", "--label", "photos")
        self.assertEqual(code, 0)
        self.assertIn("mkfs.vfat -F 32 -n PHOTOS /dev/sda2", out)

    @unittest.skipIf(os.geteuid() == 0, "running as root")
    def test_a_real_device_needs_root_and_nothing_runs(self):
        self.env["AGENTD_ROOT_SOCKET"] = str(self.tmp / "no-such.sock")
        self.refused("sys-partition", "/dev/sdb", "--table", "gpt", "--part", "rest:linux", why="needs root")
        self.refused("sys-format", "/dev/sdb1", "--fs", "ext4", why="needs root")

    @unittest.skipIf(os.geteuid() == 0, "running as root")
    def test_a_real_device_goes_to_agentd_root(self):
        import socket
        import threading
        path = self.tmp / "root.sock"
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(path))
        srv.listen()
        got = []

        def answer():
            conn, _ = srv.accept()
            with conn:
                got.append(json.loads(conn.makefile().readline()))
                conn.sendall(json.dumps({"status": "ok", "exit": 0, "output": "+ sfdisk /dev/sdb"}).encode() + b"\n")
        t = threading.Thread(target=answer)
        t.start()
        self.env["AGENTD_ROOT_SOCKET"] = str(path)
        code, out, err = self.run_("sys-partition", "/dev/sdb", "--table", "gpt", "--part", "rest:linux")
        t.join(5)
        srv.close()
        self.assertEqual(code, 0, err)
        self.assertEqual(got, [{"command": "sys-partition", "args": ["/dev/sdb", "--table", "gpt", "--part", "rest:linux"]}])
        self.assertIn("as root, through agentd-root", out)

    def test_bad_requests(self):
        self.refused("sys-partition", "--dry-run", "/dev/sdb", "--table", "gpt", "--part", "rest:linux", "--part", "1G:linux", why="only the last")
        self.refused("sys-partition", "--dry-run", "/dev/sdb", "--table", "gpt", "--part", "100G:linux", why="don't fit")
        self.refused("sys-partition", "--dry-run", "/dev/sdb", "--table", "gpt", "--part", "1G:fat", why="type is one of")
        self.refused("sys-partition", "--dry-run", "/dev/sdb", "--table", "dos", "--part", "1G:linux:name", why="a name is for gpt")
        self.refused("sys-format", "--dry-run", "/dev/sdb1", "--fs", "ntfs", why="usage")
        self.refused("sys-format", "--dry-run", "/dev/sdb1", "--fs", "vfat", "--label", "much-too-long-name", why="label")
        self.refused("sys-service", "restart", "agentd", why="safety depends on")
        self.refused("sys-service", "stop", "sysbuildd", why="safety depends on")
        self.refused("sys-service", "stop", "x;rm", why="isn't a service name")
        self.refused("sys-mount", "unmount", "/dev/nvme0n1p2", why="system's own")


@unittest.skipUnless(shutil.which("sfdisk") and shutil.which("mkfs.ext4"), "no sfdisk/mkfs here")
class Images(Base):
    def test_partition_an_image(self):
        img = self.tmp / "disk.img"
        img.write_bytes(b"")
        os.truncate(img, 64 * 2**20)
        code, out, err = self.run_("sys-partition", img, "--table", "gpt", "--part", "16M:efi:boot", "--part", "rest:linux:data", real=True)
        self.assertEqual(code, 0, out + err)
        dump = subprocess.run(["sfdisk", "-J", str(img)], capture_output=True, text=True, check=True).stdout
        parts = json.loads(dump)["partitiontable"]["partitions"]
        self.assertEqual([p.get("name") for p in parts], ["boot", "data"])
        self.assertEqual(parts[0]["size"] * 512, 16 * 2**20)

    def test_format_an_image(self):
        img = self.tmp / "fs.img"
        img.write_bytes(b"")
        os.truncate(img, 64 * 2**20)
        code, out, err = self.run_("sys-format", img, "--fs", "ext4", "--label", "data", real=True)
        self.assertEqual(code, 0, out + err)
        if shutil.which("blkid"):
            r = subprocess.run(["blkid", "-o", "export", str(img)], capture_output=True, text=True).stdout
            self.assertIn("TYPE=ext4", r)
            self.assertIn("LABEL=data", r)


if __name__ == "__main__":
    unittest.main()
