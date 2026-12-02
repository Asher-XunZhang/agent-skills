#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
exec python3 -E -s -X utf8 -B scripts/manage.py setup "$@"
