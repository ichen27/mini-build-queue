from http.client import HTTPConnection
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import dashboard
import monitor
import scheduler as q

CLI = Path(__file__).resolve().parents[1]/"mbq"


class QueueTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.enterContext(patch.dict(os.environ, MBQ_DIR=str(self.home)))

    def start(self, label, source):
        # Independent processes exercise actual locks, with a deterministic host.
        script = ("import runpy,monitor; monitor.blockers=lambda home,window: []; "
                  f"runpy.run_path({str(CLI)!r},run_name='__main__')")
        env = dict(os.environ, MBQ_DIR=str(self.home), MBQ_PARENT="")
        proc = subprocess.Popen([sys.executable, "-c", script, "run", "--label", label,
                                 "--", sys.executable, "-c", source], env=env)
        def cleanup():
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=12)
        self.addCleanup(cleanup)
        return proc

    def wait_for(self, label, status):
        for _ in range(150):
            with q.transaction(self.home) as state:
                for job in state["jobs"]:
                    if job["label"] == label and job["status"] == status:
                        return job
            time.sleep(.05)
        self.fail(str(state))

    def test_exclusion_and_exit(self):
        first = self.start("first", "import time; time.sleep(1.5)")
        self.wait_for("first", "running")
        second = self.start("second", "raise SystemExit(17)")
        self.wait_for("second", "queued")
        self.assertEqual(first.wait(timeout=8), 0)
        self.assertEqual(second.wait(timeout=8), 17)
        a = self.wait_for("first", "succeeded")
        b = self.wait_for("second", "failed")
        self.assertLessEqual(a["ended"], b["started"])
        self.assertNotIn("SystemExit", (self.home/"queue.json").read_text())

    def test_pause_order_hold_release_and_cancel(self):
        q.change(self.home, "pause")
        a = self.start("a", "raise SystemExit(99)")
        k = self.wait_for("a", "queued")["id"]
        b = self.start("b", "import time; time.sleep(30)")
        m = self.wait_for("b", "queued")["id"]
        q.change(self.home, "first", m)
        with q.transaction(self.home) as state:
            self.assertEqual(state["jobs"][0]["id"], m)
            self.assertFalse(q.eligible(state, m))
        q.change(self.home, "hold", k)
        q.change(self.home, "resume")
        self.wait_for("b", "running")
        q.change(self.home, "release", k)
        q.change(self.home, "cancel", k)
        q.change(self.home, "cancel", m)
        self.assertEqual(a.wait(timeout=8), 130)
        self.assertEqual(b.wait(timeout=8), 130)
        self.wait_for("b", "cancelled")

    def test_pressure_and_recovery(self):
        key = q.submit(self.home, "project", "worker", "build")
        window = monitor.WarningWindow()
        with (self.home/"build.lock").open("a") as slot:
            with patch.object(monitor, "blockers", return_value=["low disk"]):
                self.assertIsNone(q.launch(self.home, key, ["unused"], slot, window))
            with q.transaction(self.home) as state:
                self.assertEqual(q.find(state, key)["reason"], "low disk")
            with patch.object(monitor, "blockers", return_value=[]):
                self.assertEqual(q.launch(self.home, key, ["./nonexistent-binary"], slot, window), 127)
        key = q.submit(self.home, "project", "worker", "other")
        with patch.object(q, "alive", return_value=False), q.transaction(self.home) as state:
            self.assertEqual(q.find(state, key)["status"], "interrupted")

    def test_hold_during_sampling_discards_warning_window(self):
        key = q.submit(self.home, "project", "worker", "build")
        window = monitor.WarningWindow()

        def hold_before_dispatch(home, sample):
            sample.start, sample.last = 0, monitor.WARNING_SECONDS
            q.change(home, "hold", key)
            return []

        with ((self.home/"build.lock").open("a") as slot,
              patch.object(monitor, "blockers", side_effect=hold_before_dispatch),
              patch.object(q.subprocess, "Popen") as popen):
            self.assertIsNone(q.launch(self.home, key, ["unused"], slot, window))
            popen.assert_not_called()
            self.assertFalse(window.ready)
            self.wait_for("build", "held")

    def test_signal_during_sampling_never_starts_command(self):
        def interrupt(*_):
            signal.raise_signal(signal.SIGTERM)
            return []

        with (patch.dict(os.environ, MBQ_PARENT=""),
              patch.object(monitor, "blockers", side_effect=interrupt),
              patch.object(q.subprocess, "Popen") as popen):
            self.assertEqual(q.run(self.home, "project", "worker", "build", ["unused"]), 130)
            popen.assert_not_called()
            self.wait_for("build", "cancelled")

    def test_warning_start_recorded_without_bypassing_exclusion(self):
        first = q.submit(self.home, "project", "worker", "first")
        second = q.submit(self.home, "project", "worker", "second")
        window = monitor.WarningWindow()
        window.start, window.last = 0, monitor.WARNING_SECONDS
        with ((self.home/"build.lock").open("a") as slot,
              patch.object(monitor, "blockers", return_value=[]) as sample,
              patch.object(q.subprocess, "Popen") as popen):
            popen.return_value.pid = os.getpid()
            q.launch(self.home, first, ["unused"], slot, window)
            job = self.wait_for("first", "running")
            self.assertTrue(job["started_under_warning"])
            self.assertIsNone(q.launch(self.home, second, ["unused"], slot, monitor.WarningWindow()))
            sample.assert_called_once_with(self.home, window)
            popen.assert_called_once()

    def test_external_detection(self):
        self.assertEqual(monitor.outside_builds(["/test/xcodebuild", "/usr/bin/wasm-opt",
                                               "/bin/sh", "xcodebuild"]), ["wasm-opt", "xcodebuild"])

    def test_api_guards(self):
        server = dashboard.server(self.home, 0, "private.example")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        conn = HTTPConnection(*server.server_address, timeout=3)
        self.addCleanup(conn.close)
        def post(headers, body='{"action":"pause"}'):
            conn.request("POST", "/control", body, headers)
            res = conn.getresponse()
            res.read()
            return res.status
        headers = {"Content-Type": "application/json", "X-Queue-Control": "1",
                   "Origin": f"http://127.0.0.1:{server.server_port}"}
        self.assertEqual(post({}), 403)
        self.assertEqual(post(dict(headers, Origin="https://other.example")), 403)
        self.assertEqual(post(headers, '{"action":"run"}'), 400)
        self.assertEqual(post(headers), 200)
        proxy = dict(headers, Host="private.example", Origin="https://private.example")
        self.assertEqual(post(proxy), 403)
        self.assertEqual(post({**proxy, "X-Forwarded-Host": "private.example"}), 200)
        with q.transaction(self.home) as state:
            self.assertTrue(state["paused"])

class ResourceTests(unittest.TestCase):
    def test_group_and_idle_attribution(self):
        rows = "1 10 0.0 1024 S node\n2 10 153.2 2048 R compiler\n3 11 2.1 1024 S node"
        with patch.object(monitor, "read", return_value=rows):
            sample = monitor.processes([dict(pgid=10, project="Sample", agent="Test")])
        self.assertEqual(sample["active"], [dict(name="Sample · Test", count=2, cpu=153.2, mb=3)])
        self.assertEqual(sum(j["quiet"] for j in sample["helpers"]), 1)

    def test_mac_admission(self):
        with (patch.object(monitor, "MAC", True), patch.object(monitor, "pressure", return_value="warning"),
              patch.object(monitor, "read", return_value="/usr/bin/xcodebuild"),
              patch.object(monitor.os, "getloadavg", return_value=(1000, 0, 0)),
              patch.object(monitor.shutil, "disk_usage") as disk):
            disk.return_value.free = 2 * monitor.GIB
            reasons = monitor.blockers("/")
            self.assertIn("Memory pressure warning", reasons)
            self.assertIn("High one-minute load", reasons)
            self.assertIn("External xcodebuild", reasons)
            self.assertIn("System below 10 GiB free", reasons)
