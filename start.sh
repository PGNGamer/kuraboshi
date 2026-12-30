#!/bin/sh
# Starts Kuraboshi in practice mode on Linux or a Mac.
cd "$(dirname "$0")" || exit 1
[ -d .venv ] || python3 -m venv .venv || exit 1
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt || exit 1
exec .venv/bin/python -m kuraboshi
