#!/usr/bin/env bash
# The person submitted the same card (changing the retry count) twice with the same option in the Orca panel, and both submits piled up before the hub woke. Checks that the hub runs it once and only acks the second submit.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/../_lib/fixture-lib.sh"
qin retry
qadd c-retry
ackall
panel submit1 submit2
rm -rf .fake/dq
