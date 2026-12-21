# Mini Build Queue

Share one heavy build slot across terminals and projects on the same Mac.
Queue up foreground commands, change the order from a private dashboard,
and let light work continue. A command keeps its submitter’s environment,
working directory, output streams and exit status.

![Example dashboard with synthetic workloads](examples/preview.png)

## Quickstart

Use Python 3.13 or newer on macOS. No runtime packages are required.
The queue also runs on Linux with limited telemetry and no macOS admission checks.

```sh
git clone https://github.com/ichen27/mini-build-queue.git
cd mini-build-queue
export PATH="$PWD:$PATH"
mbq serve
```

Open [the local dashboard](http://127.0.0.1:8976/). In another terminal
in the same checkout, submit two sample jobs. Keep that terminal open.

```sh
./mbq run --project Demo --agent Web --label "First build" -- sleep 12 &
./mbq run --project Demo --agent Mobile --label "Second build" -- sleep 5 &
wait
./mbq status
```

The first submission to acquire the queue lock runs first. One job runs at
a time. The dashboard is optional. Stop it with Ctrl+C without stopping the
runners. Add the checkout to your PATH in each submitting shell. From an
Xcode project directory, for example, run
`mbq run --project Orbit --agent Mobile --label "Debug" -- xcodebuild -jobs 2 -scheme Orbit build`.

## Operation

- Use `mbq pause` and `mbq resume` to stop and restart dispatch. Current work continues.
- Copy the ID from stderr or `mbq status`. Use `mbq first ID`, `mbq hold ID`,
  `mbq release ID` or `mbq cancel ID`. The same controls are in the dashboard.
  Cancelling sends TERM to the job’s process group, then KILL after eight seconds
  if needed. Interrupted output may be incomplete. Cancellation returns 130.
- Wrap the outer foreground build once. Avoid daemons, interactive commands,
  detached subprocesses and nested queue calls. A job must keep its runner
  alive while waiting. Exited owners are reconciled on the next state read.
  A surviving child group can keep the slot occupied. Check it before intervening.
- Jobs submitted outside the wrapper are unmanaged. On macOS the runner waits
  for detected Xcode builds, Swift frontend processes, wasm-opt and batch Unity
  jobs. Detection is best effort. External commands can start at any time.
- New work waits if macOS reports critical or unknown memory pressure, either
  the system or state volume has less than 10 GiB available, or one-minute
  load exceeds twice the CPU count. A memory warning triggers the extra checks
  below. The queue never stops a running job because of later pressure.
- Telemetry updates on demand. Memory estimates sum anonymous, wired and
  compressed physical pages. CPU per process is in core equivalents. Groups
  use the submitted process group where possible. RSS can double-count shared
  pages. Some devices do not report GPU utilization. Helper counts are
  observations only. Quiet workers and processes with parent PID 1 may be needed.

### Starting during a memory warning

macOS can keep reporting a warning while CPU capacity is available and swap
activity has stopped. When the slot is free, the first eligible runner can start
under a warning after at least 10 seconds of samples that meet all these checks.

- At least 50% CPU idle in each one-second measurement.
- At least 2 GiB of estimated headroom on each sample. This estimate subtracts
  anonymous, wired and physical compressor pages from total RAM. It can include
  reclaimable cache, and the next build may need more memory.
- No new swap-outs and at most 16 MiB of swap-ins across the whole window.
  The amount already on disk does not establish current paging activity.

Missing readings, counter resets, gaps over four seconds, other blockers
or loss of the first position restart observation. Normal pressure needs no
extra sampling. All paths keep the same single build lock. Check the first
waiting job for the current reason. The dashboard and `mbq status` mark jobs
that started during a warning (`started_under_warning`).

After an upgrade, existing runners keep the policy they loaded at submission.
Let them finish. Refresh the dashboard to load the updated display. Restarting
the dashboard alone cannot change an existing runner's admission checks.

## Configuration and trust

The default data directory is `~/.mini-build-queue`. Override with `MBQ_DIR`
or a single absolute path in an ignored `state.local` file next to the CLI.
Use the same private local directory for every runner and server. It holds
lock files, queue metadata and the last 50 completed jobs. Keep secrets out of
labels. Commands and output are not stored there. The web UI shows ten recent jobs.

The HTTP server binds only to 127.0.0.1 on `PORT` (default 8976).
Use a trusted single-user system. Local clients can control jobs.
For remote use, place it behind an authenticated owner-only HTTPS reverse proxy.
Put the accepted hostname alone in `proxy.local` and have the proxy preserve
Host and set X-Forwarded-Host to that hostname. Proxy headers alone do not
authenticate a user. Never expose the port publicly. The server accepts
scheduling actions only. It cannot submit commands. Check readiness at `/health`.
To roll back, pause dispatch, allow work to drain, then restore the previous
checkout and restart the server with the same state directory.

## Validation and artifacts

Run `bash ci/run.sh` with Python 3.13+ and Node.js 22+ on PATH. It checks syntax
and exercises contention, ordering, cancellation, failure recovery, pressure
gates, telemetry grouping and HTTP request checks with disposable state.
The hosted Linux test uses fixtures for Mac-specific readings.

The executable [mbq](mbq), [scheduler](scheduler.py), [sampler](monitor.py),
[server](dashboard.py) and [browser files](web/) are the editable distribution.
The [PNG preview](examples/preview.png) uses fictional data. To recreate it,
install Playwright for Python and Chromium in a development environment,
start the local server on the default port, then run `python3 examples/preview.py`.
Live job records, host configuration and credentials stay local.

Report issues with OS, Python version and redacted reproduction steps. For
changes, add a regression test and submit a focused pull request. Code and
included artwork are covered by the [MIT license](LICENSE).
