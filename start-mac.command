#!/bin/bash
# Double-click to start Real Estate Outreach on a Mac.
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is not installed. Get it from https://www.python.org/downloads/ and try again."
  read -r -p "Press Enter to close."
  exit 1
fi
if [ ! -d ".venv" ]; then
  echo "First run: setting things up (takes a minute)..."
  python3 -m venv .venv || exit 1
fi
./.venv/bin/python -m pip install -q --upgrade pip >/dev/null 2>&1
./.venv/bin/python -m pip install -q -r requirements.txt || exit 1
./.venv/bin/python app.py
