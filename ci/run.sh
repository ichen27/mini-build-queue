#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m compileall -q mbq scheduler.py monitor.py dashboard.py tests
node --check web/app.js
python3 -m unittest discover -s tests -v
