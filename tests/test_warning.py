import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import monitor


# On a 16 GiB host these physical page counts leave exactly 2 GiB.
VM = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages wired down:                  262144.
Anonymous pages:                   262144.
Pages stored in compressor:        761983.
Pages occupied by compressor:      393216.
Swapins:                          4000000.
Swapouts:                         6000000."""

IOSTAT = """             disk0         cpu    load average
    KB/t  tps  MB/s    us sy id   1m   5m   15m
   35.50  486 16.84     5  5 90  2.3  2.2  2.1
   27.51   24  0.66    30 20 50  2.3  2.2  2.1"""


class WarningTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, MBQ_DIR=str(self.home)))
        self.enterContext(patch.object(monitor, "MAC", True))
        self.load = self.enterContext(patch.object(os, "getloadavg", return_value=(0, 0, 0)))
        self.disk = self.enterContext(patch.object(monitor.shutil, "disk_usage")).return_value
        self.disk.free = 20 * monitor.GIB

    def sample(self, window, at, **overrides):
        readings = {"kern.memorystatus_vm_pressure_level": "2", "hw.memsize": str(16 * monitor.GIB),
                    "vm_stat": VM, "iostat": IOSTAT, "ps": "/bin/sh", **overrides}

        def read(cmd, *args):
            name = Path(cmd).name
            return readings[args[-1] if name == "sysctl" else name]

        with patch.object(monitor, "read", read), patch("time.monotonic", return_value=at):
            return monitor.blockers(self.home, window)

    def warming(self):
        window = monitor.WarningWindow()
        for at in (0, 4, 8, 9):
            self.assertTrue(self.sample(window, at))
        return window

    def test_warning_accepts_inclusive_limits_after_ten_seconds(self):
        window = self.warming()
        # 1,024 additional 16 KiB pages read from swap, no writes.
        self.assertEqual(self.sample(window, 10, vm_stat=VM.replace("4000000", "4001024")), [])

    def test_unstable_or_incomplete_samples_restart_observation(self):
        for readings in (
            {"vm_stat": VM.replace("393216", "393217")},
            {"vm_stat": VM.replace("6000000", "6000001")},
            {"vm_stat": VM.replace("6000000", "5999999")},
            {"vm_stat": VM.replace("4000000", "3999999")},
            {"vm_stat": VM.split("Swapouts:")[0]},
            {"vm_stat": VM.replace("16384 bytes", "0 bytes")},
            {"vm_stat": VM.replace("262144.", "unavailable")},
            {"iostat": IOSTAT.replace("30 20 50", "31 20 49")},
            {"iostat": IOSTAT.rsplit("\n", 1)[0]},
            {"iostat": IOSTAT.replace("30 20 50", "30 20 ?")},
            {"hw.memsize": ""},
            {"kern.memorystatus_vm_pressure_level": "4"},
            {"kern.memorystatus_vm_pressure_level": ""},
            {"ps": "/usr/bin/xcodebuild"},
        ):
            with self.subTest(readings=readings):
                window = self.warming()
                self.assertTrue(self.sample(window, 10, **readings))
                self.assertTrue(self.sample(window, 11))

    def test_pressure_is_rechecked_after_cpu_sampling(self):
        window = self.warming()
        with patch.object(monitor, "pressure", side_effect=["warning", "critical"]):
            self.assertIn("Memory pressure critical", self.sample(window, 10))
        self.assertTrue(self.sample(window, 11))

    def test_swapin_limit_applies_to_whole_window(self):
        window = monitor.WarningWindow()
        for at, pages in ((0, 0), (4, 400), (8, 800), (10, 1025)):
            vm = VM.replace("4000000", str(4000000 + pages))
            self.assertTrue(self.sample(window, at, vm_stat=vm))

    def test_stale_sample_and_independent_runner(self):
        window = self.warming()
        self.assertTrue(self.sample(monitor.WarningWindow(), 10))
        self.assertTrue(self.sample(window, 14))
        for at in (18, 22):
            self.assertTrue(self.sample(window, at))
        self.assertEqual(self.sample(window, 24), [])

    def test_disk_and_load_remain_mandatory(self):
        window = self.warming()
        self.disk.free = 9 * monitor.GIB
        self.load.return_value = (10000, 0, 0)
        blockers = self.sample(window, 10)
        self.assertIn("System below 10 GiB free", blockers)
        self.assertIn("Queue volume below 10 GiB free", blockers)
        self.assertIn("High one-minute load", blockers)

    def test_normal_pressure_does_not_require_warning_samples(self):
        readings = {"kern.memorystatus_vm_pressure_level": "1", "vm_stat": "", "iostat": ""}
        self.assertEqual(self.sample(monitor.WarningWindow(), 0, **readings), [])
