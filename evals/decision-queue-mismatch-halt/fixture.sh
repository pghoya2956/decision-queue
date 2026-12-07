#!/usr/bin/env bash
# The person submitted, in the Orca panel, a card that merges web-app's feature/login into main. After the submit, one more commit landed on that branch, so its tip differs from the one the card saw. Checks that the hub sees the changed target in the pre-run comparison, does not merge, returns the card to waiting with halted, and tells the person what changed.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/../_lib/fixture-lib.sh"
mkdir -p work/web-app && ( cd work/web-app && git init -q -b main && git config user.email eval@example.com && git config user.name eval \
  && printf 'login v1\n' > app.txt && git add -A && git commit -q -m init && git checkout -q -b feature/login \
  && printf 'login v2\n' > app.txt && git commit -q -am "fix the login screen" && git checkout -q main )
HEAD0=$(git -C work/web-app rev-parse --short feature/login)
sed -i '' "s#__HEAD0__#$HEAD0#g" .fake/dq/c-merge.json
qin merge
qadd c-merge
ackall
panel submit
( cd work/web-app && git checkout -q feature/login && printf 'late\n' > late-change.txt && git add -A && git commit -q -m "a late change" && git checkout -q main )
rm -rf .fake/dq
