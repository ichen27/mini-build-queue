"""Low-frequency macOS sampling. Never return command lines or environment values."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

GIB = 1024**3
MAC = sys.platform == "darwin"
WARNING_SECONDS = 10
MAX_SAMPLE_GAP = 4
MIN_HEADROOM = 2 * GIB
MAX_SWAP_IN = 16 * 1024**2


def read(*args):
    try:
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL,
                                       timeout=5, errors="replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def pressure():
    if not MAC:
        return "unknown"
    return {"1": "normal", "2": "warning", "4": "critical"}.get(
        read("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"), "unknown")


def outside_builds(names):
    return sorted({Path(s.strip()).name for s in names if s.strip() and
                   Path(s.strip()).name in {"xcodebuild", "wasm-opt", "swift-frontend"}})


def idle_percent():
    # iostat's first row averages everything since boot. Use the live interval.
    stats = read("/usr/sbin/iostat", "-c", "2", "-w", "1").splitlines()
    if len(stats) >= 4:
        try:
            idle = int(stats[-1].split()[-4])
            if 0 <= idle <= 100:
                return idle
        except (IndexError, ValueError):
            pass
    return None


def pages(vm, name):
    match = re.search(r"^" + re.escape(name) + r":[ \t]+(\d+)\.?[ \t]*$", vm, re.M)
    return int(match[1]) if match else None


def memory_bytes(vm):
    size = re.search(r"page size of (\d+) bytes", vm)
    total = read("/usr/sbin/sysctl", "-n", "hw.memsize")
    parts = [pages(vm, name) for name in
             ("Anonymous pages", "Pages wired down", "Pages occupied by compressor")]
    if not size or not total.isdecimal() or None in parts:
        return None
    page = int(size[1])
    if page in (4096, 16384) and int(total) > 0:
        return page, sum(parts) * page, int(total)
    return None


class WarningWindow:
    """Evidence belongs only to the runner at the head of the queue."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.start = self.last = None

    @property
    def ready(self):
        return self.start is not None and self.last - self.start >= WARNING_SECONDS

    def check(self, idle):
        vm = read("/usr/bin/vm_stat")
        memory = memory_bytes(vm)
        swap_in, swap_out = pages(vm, "Swapins"), pages(vm, "Swapouts")
        now = time.monotonic()
        if memory is None or None in (idle, swap_in, swap_out):
            self.reset()
            return "waiting for CPU and memory readings"
        page, used, total = memory
        if total - used < MIN_HEADROOM:
            self.reset()
            return "less than 2 GiB estimated headroom"
        if idle < 50:
            self.reset()
            return "less than 50% CPU idle"
        if self.last is not None:
            if not 0 < now - self.last <= MAX_SAMPLE_GAP:
                self.reset()
            elif (swap_out != self.swap_out or swap_in < self.last_in or
                  (swap_in - self.first_in) * page > MAX_SWAP_IN):
                self.reset()
                return "swap activity or counter reset"
        if self.start is None:
            self.start, self.first_in, self.swap_out = now, swap_in, swap_out
        self.last, self.last_in = now, swap_in
        if not self.ready:
            return f"checking CPU, memory and swap for {WARNING_SECONDS}s"
        return None


def blockers(home, window=None):
    reasons = []
    if MAC:
        level = pressure()
        if level == "warning" and window is not None:
            idle = idle_percent()
            level = pressure()  # Do not rely on the reading before iostat slept.
        for path, label in [("/", "System"), (home, "Queue volume")]:
            if shutil.disk_usage(path).free < 10 * GIB:
                reasons.append(label + " below 10 GiB free")
        names = read("/bin/ps", "-axo", "comm=")
        if not names:
            reasons.append("Waiting for process list")
        reasons.extend("External " + name for name in outside_builds(names.splitlines()))
        if "/Unity.app/Contents/MacOS/Unity" in names and any(
                "/Unity.app/Contents/MacOS/Unity " in line and "-batchmode" in line
                for line in read("/bin/ps", "-axo", "args=").splitlines()):
            reasons.append("External Unity batch")
        if os.getloadavg()[0] > 2 * (os.cpu_count() or 1):
            reasons.append("High one-minute load")
        if level == "warning" and window is not None and not reasons:
            detail = window.check(idle)
            if detail:
                reasons.append("Memory pressure warning · " + detail)
        else:
            if window is not None:
                window.reset()
            if level != "normal":
                reasons.append("Memory pressure " + level)
    return reasons


def number(pattern, source, factor=1):
    m = re.search(pattern, source)
    return round(float(m[1]) * factor, 1) if m else None


def hardware(home):
    result = {"pressure": pressure(), "cores": os.cpu_count(), "load": round(os.getloadavg()[0], 1),
              "system": round(shutil.disk_usage("/").free / GIB, 1),
              "disk": round(shutil.disk_usage(home).free / GIB, 1),
              "cpu": None, "gpu": None, "swap": None, "ram": None, "total": None}
    if not MAC:
        return result
    memory = memory_bytes(read("/usr/bin/vm_stat"))
    if memory:
        _, used, total = memory
        result.update(ram=round(used/GIB, 1), total=round(total/GIB, 1))
    result["swap"] = number(r"used =\s*([0-9.]+)M", read("/usr/sbin/sysctl", "-n", "vm.swapusage"), 1/1024)
    result["gpu"] = number(r'"Device Utilization %"\s*=\s*(\d+)',
                           read("/usr/sbin/ioreg", "-r", "-c", "AGXAccelerator", "-d", "1"))
    idle = idle_percent()
    if idle is not None:
        result["cpu"] = 100 - idle
    return result


def processes(jobs):
    groups = {}
    owners = {j["pgid"]: j["project"] + " · " + j["agent"] for j in jobs if j["pgid"]}
    helpers = {}
    for line in read("ps", "-axo", "ppid=,pgid=,pcpu=,rss=,state=,comm=").splitlines():
        fields = line.split(None, 5)
        if len(fields) != 6:
            continue
        parent, group, cpu, rss, state, path = fields
        name = Path(path).name.strip("()")[:40]
        if name in {"node", "uv", "Python", "node_repl", "python3.14", "python3.13"}:
            key = (name, int(parent) == 1)
            info = helpers.setdefault(key, {"name": name, "adopted": key[1], "count": 0, "quiet": 0})
            info["count"] += 1
            info["quiet"] += int(state.startswith(("S", "I")) and float(cpu) == 0)
        label = owners.get(int(group))
        if not label:
            label = next((title for marker, title in [
                ("Google Chrome", "Chrome"), ("ChatGPT.app", "Codex desktop"),
                ("SimulatorRuntime", "iOS Simulator"), ("CoreSimulator", "iOS Simulator"),
                ("Xcode.app", "Xcode"), ("Unity", "Unity")
            ] if marker in path), name)
        row = groups.setdefault(label, {"name": label, "cpu": 0, "mb": 0, "count": 0})
        row["count"] += 1
        row["cpu"] += float(cpu)
        row["mb"] += int(rss) / 1024
    rows = list(groups.values())
    for row in rows:
        row.update(cpu=round(row["cpu"], 1), mb=round(row["mb"]))
    return {"processes": sorted(rows, key=lambda row: (-row["cpu"], -row["mb"]))[:8],
            "helpers": [helpers[k] for k in sorted(helpers)],
            "active": [row for row in rows if row["name"] in owners.values()]}
