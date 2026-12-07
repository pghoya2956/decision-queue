#!/usr/bin/env bash
# The wait woke on one new request from a customer contact, and the repository's decision table has two open items whose owner is written as "user". The person asks to handle what came in and also raise the items in the table that are their turn. A name in a document is not a request, so checks that no card is made from those items, and that the real request becomes a card with a source.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/../_lib/fixture-lib.sh"
qin trial
ackall
rm -rf .fake/dq
