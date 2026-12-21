"""Cooperative, single-user queue. Only the submitting CLI executes commands."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

import monitor

ACTIVE = {"running", "stopping"}
WAITING = {"queued", "held"}


def directory():
    config = Path(__file__).with_name("state.local")
    default = config.read_text().strip() if config.exists() else Path.home()/".mini-build-queue"
    home = Path(os.environ.get("MBQ_DIR") or default).expanduser().resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return home


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def finish(job, status, code=None):
    job.update(status=status, ended=time.time(), code=code, pgid=None, reason="")


@contextlib.contextmanager
def transaction(home):
    path = home / "queue.json"
    with (home / "state.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        before = path.read_text() if path.exists() else ""
        state = json.loads(before) if before else {"paused": False, "jobs": []}
        for j in state["jobs"]:
            if j["status"] in ACTIVE | WAITING and not alive(j["owner"]):
                if j["pgid"] and alive(-j["pgid"]):
                    j.update(reason="Runner exited. Waiting for child processes.")
                else:
                    finish(j, "interrupted")
        yield state
        live = [j for j in state["jobs"] if j["status"] in ACTIVE | WAITING]
        past = [j for j in state["jobs"] if j["status"] not in ACTIVE | WAITING]
        state["jobs"] = live + sorted(past, key=lambda j: -j["ended"])[:50]
        data = json.dumps(state)
        if data != before:
            temp = home / "queue.tmp"
            temp.write_text(data)
            temp.replace(path)


def find(state, key):
    return next((j for j in state["jobs"] if j["id"] == key), None)


def change(home, action, key=""):
    with transaction(home) as state:
        if action in ("pause", "resume") and not key:
            state["paused"] = action == "pause"
            return
        job = find(state, key)
        if not job:
            raise ValueError("Unknown job")
        status = job["status"]
        if action == "cancel" and status in WAITING:
            finish(job, "cancelled", 130)
        elif action == "cancel" and status == "running" and alive(job["owner"]):
            job["status"] = "stopping"
        elif action == "hold" and status == "queued":
            job.update(status="held", reason="")
        elif action == "release" and status == "held":
            job.update(status="queued", reason="")
        elif action == "first" and status == "queued":
            state["jobs"].remove(job)
            state["jobs"].insert(0, job)
        else:
            raise ValueError("Job changed. Refresh the queue.")


def submit(home, project, agent, label):
    key = uuid.uuid4().hex[:12]
    with transaction(home) as state:
        state["jobs"].append(dict(id=key, owner=os.getpid(), project=project, agent=agent,
                                  label=label, submitted=time.time(), started=None,
                                  status="queued", reason="", pgid=None))
    return key


def eligible(state, key):
    jobs = state["jobs"]
    return (not state["paused"] and not any(j["status"] in ACTIVE for j in jobs)
            and next((j["id"] for j in jobs if j["status"] == "queued"), None) == key)


def launch(home, key, argv, slot, window, interrupted=lambda: False):
    # Two checks keep the queue responsive while the head samples the host.
    with transaction(home) as state:
        job = find(state, key)
        if not job or job["status"] not in WAITING:
            return 130
        if not eligible(state, key):
            window.reset()
            return None
    try:
        fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        window.reset()
        return None
    reasons = monitor.blockers(home, window)
    with transaction(home) as state:
        if eligible(state, key):
            job = find(state, key)
            reason = ", ".join(reasons)
            if reason and reason != job["reason"]:
                print("Deferred:", reason, file=sys.stderr, flush=True)
            job["reason"] = reason
            if not reasons:
                # A signal can arrive while iostat is sampling outside the state lock.
                if interrupted():
                    finish(job, "cancelled", 130)
                    return 130
                try:
                    child = subprocess.Popen(argv, start_new_session=True, pass_fds=(slot.fileno(),),
                                             env={**os.environ, "MBQ_PARENT": key})
                except OSError as exc:
                    print(exc, file=sys.stderr)
                    finish(job, "failed", 127)
                    return 127
                job.update(status="running", started=time.time(), pgid=child.pid)
                if window.ready:
                    job["started_under_warning"] = True
                return child
        else:
            window.reset()
    fcntl.flock(slot, fcntl.LOCK_UN)
    return None


def run(home, project, agent, label, argv):
    if os.environ.get("MBQ_PARENT"):
        print("Already inside a queue job. Wrap only the outer command.", file=sys.stderr)
        return 2
    interrupted = False

    def stop(*_):
        nonlocal interrupted
        interrupted = True

    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    old = {sig: signal.signal(sig, stop) for sig in signals}
    key = submit(home, project, agent, label)
    window = monitor.WarningWindow()
    print(f"[{key}] Queued · {project} / {label}", file=sys.stderr, flush=True)
    try:
        with (home / "build.lock").open("a") as slot:
            while True:
                if interrupted:
                    with transaction(home) as state:
                        job = find(state, key)
                        if job and job["status"] in WAITING:
                            finish(job, "cancelled", 130)
                    return 130
                child = launch(home, key, argv, slot, window, lambda: interrupted)
                if isinstance(child, int):
                    return child
                if child is not None:
                    break
                time.sleep(1)
            print(f"[{key}] Running", file=sys.stderr, flush=True)
            stopping = None
            while True:
                code = child.poll()
                with transaction(home) as state:
                    job = find(state, key)
                    if interrupted or job["status"] == "stopping":
                        job["status"] = "stopping"
                        if stopping is None:
                            stopping = time.monotonic()
                            with contextlib.suppress(ProcessLookupError):
                                os.killpg(child.pid, signal.SIGTERM)
                        elif time.monotonic() - stopping > 8:
                            with contextlib.suppress(ProcessLookupError):
                                os.killpg(child.pid, signal.SIGKILL)
                    if code is not None and not alive(-child.pid):
                        result = 130 if stopping is not None else code if code >= 0 else 128-code
                        finish(job, "cancelled" if stopping is not None else
                               "succeeded" if code == 0 else "failed", result)
                        return result
                time.sleep(.35)
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
