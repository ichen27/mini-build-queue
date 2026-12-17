"""Low-frequency macOS sampling. Never return command lines or environment values."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

GIB = 1024**3
MAC = sys.platform == "darwin"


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


def blockers(home):
    reasons = []
    if MAC:
        level = pressure()
        if level != "normal":
            reasons.append("Memory pressure " + level)
        for path, label in [("/", "System"), (home, "Queue volume")]:
            if shutil.disk_usage(path).free < 10 * GIB:
                reasons.append(label + " below 10 GiB free")
        names = read("/bin/ps", "-axo", "comm=")
        if not names:
            reasons.append("Waiting for process list")
        reasons.extend("External " + name for name in outside_builds(names.splitlines()))
        if any("/Unity.app/Contents/MacOS/Unity " in line and "-batchmode" in line
               for line in read("/bin/ps", "-axo", "args=").splitlines()
               if line.strip().split(" ", 1)[0].endswith("/Unity")):
            reasons.append("External Unity batch")
        if os.getloadavg()[0] > 2 * (os.cpu_count() or 1):
            reasons.append("High one-minute load")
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
    vm = read("/usr/bin/vm_stat")
    page = number(r"page size of (\d+)", vm)
    total = number(r"(\d+)", read("/usr/sbin/sysctl", "-n", "hw.memsize"), 1/GIB)
    parts = [number(re.escape(k) + r":\s+(\d+)", vm) for k in
             ["Anonymous pages", "Pages wired down", "Pages occupied by compressor"]]
    if page and total and None not in parts:
        result.update(ram=round(sum(parts)*page/GIB, 1), total=total)
    result["swap"] = number(r"used =\s*([0-9.]+)M", read("/usr/sbin/sysctl", "-n", "vm.swapusage"), 1/1024)
    result["gpu"] = number(r'"Device Utilization %"\s*=\s*(\d+)',
                           read("/usr/sbin/ioreg", "-r", "-c", "AGXAccelerator", "-d", "1"))
    stats = read("/usr/sbin/iostat", "-c", "2", "-w", "1").splitlines()
    if len(stats) >= 4:
        try:
            result["cpu"] = 100 - int(stats[-1].split()[-4])
        except (IndexError, ValueError):
            pass
    return result


def processes(jobs):
    groups = {}
    owners = {j["pgid"]: j["project"] + " · " + j["agent"] for j in jobs if j["pgid"]}
    helpers = {}
    for line in read("ps", "-axo", "pid=,ppid=,pgid=,pcpu=,rss=,comm=").splitlines():
        fields = line.split(None, 5)
        if len(fields) != 6:
            continue
        pid, parent, group, cpu, rss, path = fields
        name = Path(path).name.strip("()")[:40]
        if name in {"node", "uv", "Python", "node_repl", "python3.14", "python3.13"}:
            key = (name, int(parent) == 1)
            helpers[key] = helpers.get(key, 0) + 1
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
            "helpers": [{"name": name, "adopted": adopted, "count": count}
                        for (name, adopted), count in sorted(helpers.items())]}
