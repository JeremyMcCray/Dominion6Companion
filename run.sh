#!/usr/bin/env bash
# Dominions 6 Companion launcher (macOS / Linux)
cd "$(dirname "$0")"
exec python3 server.py "$@"
