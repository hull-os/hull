import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bin"))
import hull_hwcheck as hc  # noqa: E402


def hw(ram, cores=4, vram=0.0, virtual=True, disk=50.0):
    return {"ram_gb": ram, "cores": cores, "gpu": "", "vram_gb": vram, "virtual": virtual, "virt": "kvm" if virtual else "", "disk_free_gb": disk}


class Recommend(unittest.TestCase):
    def test_4gb_vm_gets_a_tiny_model(self):
        r = hc.recommend(hw(4))
        self.assertEqual(r["model"], "qwen3:0.6b")
        self.assertEqual(r["upgrade"]["model"], "qwen3:1.7b")

    def test_under_3_5gb_is_steered_to_the_cloud(self):
        r = hc.recommend(hw(3))
        self.assertIsNone(r["model"])
        self.assertEqual(r["verdict"], "cloud")
        self.assertIn("Claude or Codex", r["advice"])

    def test_8gb_vm_gets_the_4b(self):
        r = hc.recommend(hw(8))
        self.assertEqual(r["model"], "qwen3:4b")
        self.assertIn("more memory", r["upgrade"]["needs"])     # it is a VM: say what a bigger model needs

    def test_16gb_vm_with_few_cores_still_4b_with_many_cores_8b(self):
        self.assertEqual(hc.recommend(hw(16, cores=4))["model"], "qwen3:4b")      # slow CPU: bigger models answer too slowly
        self.assertEqual(hc.recommend(hw(16, cores=8))["model"], "qwen3:8b")

    def test_a_real_gpu_loads_the_model_into_video_memory(self):
        r = hc.recommend(hw(32, cores=16, vram=8, virtual=False))
        self.assertEqual(r["model"], "qwen3:8b")             # 5.2 GB * 1.25 = 6.5 <= 8; the 14b would be split with the CPU
        self.assertIn("video memory", r["why"])

    def test_cpu_only_says_it_is_slow_and_a_gpu_does_not(self):
        self.assertIn("slow", hc.recommend(hw(8))["why"])
        self.assertNotIn("slow", hc.recommend(hw(32, cores=16, vram=8, virtual=False))["why"])

    def test_a_gpu_in_a_vm_does_not_count(self):
        self.assertNotIn("video memory", hc.recommend(hw(16, cores=8, vram=24, virtual=True))["why"])

    def test_disk_limits_the_choice(self):
        self.assertEqual(hc.recommend(hw(32, cores=16, disk=4.0))["model"], "qwen3:1.7b")   # a model needs its size + 2 GB free; the 4b needs 4.5
        self.assertEqual(hc.recommend(hw(32, cores=16, disk=2.0))["verdict"], "cloud")

    def test_the_top_has_no_upgrade(self):
        self.assertIsNone(hc.recommend(hw(128, cores=32, vram=48, virtual=False))["upgrade"])

    def test_voice_models(self):
        self.assertTrue(hc.voice_fits(hw(8)))
        self.assertFalse(hc.voice_fits(hw(2)))
        self.assertFalse(hc.voice_fits(hw(8, disk=1.0)))


if __name__ == "__main__":
    unittest.main()
