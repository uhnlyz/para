#!/bin/sh
set -eu
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
printf '\nOpen http://127.0.0.1:8765 in your browser.\n'
.venv/bin/python server.py
