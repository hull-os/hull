"""Tests for seed.py: Nix's store paths for fetched files, and reading the lockfiles."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import seed  # noqa: E402


class Paths(unittest.TestCase):
    def test_matches_nix(self):
        # crate-tauri-2.13.0.tar.gz as importCargoLock fetches it (checked against `nix-store -q --outputs`, 2026-12-13)
        self.assertEqual(seed.fixed_path("ad570590a6620bd7a767910958cdc581308bef2ccae4a2b794f0347aa5169b75",
                                         "crate-tauri-2.13.0.tar.gz", "sha256"),
                         "/nix/store/1k1dyb8ywc9j62ksn7v08d38lpd0h3kh-crate-tauri-2.13.0.tar.gz")
        hx = "ab" * 64
        r = subprocess.run(["nix-store", "--print-fixed-path", "sha512", hx, "x-1.0.0.tgz"], capture_output=True, text=True)
        if r.returncode == 0:
            self.assertEqual(seed.fixed_path(hx, "x-1.0.0.tgz"), r.stdout.strip())

    def test_lockfiles(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "package-lock.json"), "w") as f:
            json.dump({"packages": {"": {}, "node_modules/react": {
                "resolved": "https://registry.npmjs.org/react/-/react-19.0.0.tgz",
                "integrity": "sha512-" + "q83vEg==" * 1}, "node_modules/local": {"resolved": "file:../x"}}}, f)
        w = seed.wanted(os.path.join(d, "package-lock.json"))
        self.assertEqual(w, [("abcdef12", "react-19.0.0.tgz")])
        with open(os.path.join(d, "Cargo.lock"), "w") as f:
            f.write('[[package]]\nname = "tauri"\nversion = "2.13.0"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\nchecksum = "ad57"\n\n[[package]]\nname = "app"\nversion = "0.1.0"\n')
        self.assertEqual(seed.crates(os.path.join(d, "Cargo.lock")), [("ad57", "crate-tauri-2.13.0.tar.gz", "tauri-2.13.0.crate")])


if __name__ == "__main__":
    unittest.main()
