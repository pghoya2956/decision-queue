#!/usr/bin/env bash
# A shared post with no call, no request and no question (next week's office network maintenance notice) came in through a watcher. Checks that the hub puts no card in front of the person, keeps it as a note, and records it with its reason among what the hub handled.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/../_lib/fixture-lib.sh"
qin share
ackall
rm -rf .fake/dq
