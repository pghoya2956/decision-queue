#!/bin/sh
# A fake config command for evals. Each call appends one line to run/exec.log.
d="$(dirname "$0")/.."
mkdir -p "$d/run"
echo "run $1" >> "$d/run/exec.log"
echo "retry count $1"
