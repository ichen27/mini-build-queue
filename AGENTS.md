# Mini Build Queue

Use Python 3.13+ on a POSIX host. Keep the runtime standard-library only.
The CLI owns command execution and the process group. The server is a private
observer and queue controller. Never expose an endpoint for launching commands
or signalling arbitrary processes. Keep host-specific files out of Git.
Use a temporary MBQ_DIR for every test. Run bash ci/run.sh before opening
a focused pull request. Verify the hosted test on the current commit and
review the diff before merging to main. Test macOS telemetry on a Mac.
See README.md for setup and rollback.

## Shipping decisions

2026-12-16 · Mini Build Queue, descriptive name. Public GitHub repository
under MIT. Deploy privately to Limelight Labs OS. No announcement.
