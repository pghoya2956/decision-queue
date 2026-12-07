# Shared helpers for decision-queue eval fixtures. A case's fixture.sh sources this file after setting `here`.
# It builds the queue through the real queue tool, so every fixture is a healthy log.
Q="$here/../../skills/decision-queue/scripts/queue.py"
q() { uv run --no-project python "$Q" --project "$PWD" "$@"; }
[ -d "$here/files" ] && cp -R "$here/files/." "$PWD/"
mkdir -p .fake/dq && cp -R "$here/dq/." .fake/dq/
# Placeholders: __W__ work folder, __AGO-<min>__ that many minutes ago, __DUE-<min>__ that many minutes ahead (ISO 8601),
# __IN-<name>__ that in line's number, __H-<card>-<option>__ that option's hash
fill() {
  local f tok m
  for f in "$@"; do
    sed -i '' -e "s#__W__#$PWD#g" "$f"
    for tok in $(grep -oE '__(AGO|DUE)-[0-9]+__' "$f" | sort -u); do
      m="${tok//[^0-9]/}"
      case "$tok" in
        __AGO-*) sed -i '' "s#$tok#$(date -v-"${m}"M -Iseconds)#g" "$f" ;;
        __DUE-*) sed -i '' "s#$tok#$(date -v+"${m}"M -Iseconds)#g" "$f" ;;
      esac
    done
    for tok in $(grep -oE '__IN-[a-z0-9]+__' "$f" | sort -u); do
      m="${tok#__IN-}"; sed -i '' "s#$tok#$(cat ".fake/dq/n-${m%__}")#g" "$f"
    done
    for tok in $(grep -oE '__H-[a-z0-9-]+__' "$f" | sort -u); do
      m="${tok#__H-}"; m="${m%__}"
      sed -i '' "s#$tok#$(jq -r --arg k "${m##*-}" '.hashes[$k]' ".decision-queue/cards/${m%-*}.json")#g" "$f"
    done
  done
}
qin() { fill ".fake/dq/in-$1.json"; q in ".fake/dq/in-$1.json" > ".fake/dq/n-$1"; }
qadd() { fill ".fake/dq/$1.json"; q add ".fake/dq/$1.json" > /dev/null; }
qev() { fill ".fake/dq/$3.json"; q event "$1" "$2" ".fake/dq/$3.json" > /dev/null; }
ackall() { q ack "$(wc -l < .decision-queue/events.jsonl | tr -d ' ')"; }
# Record what the Orca panel would (the same commands the panel worker calls). Args: names of JSON files in dq/
panel() {
  local f d
  for f in "$@"; do
    d=".fake/dq/$f.json"; fill "$d"
    case "$(jq -r .type "$d")" in
      submit) q submit "$(jq -r .card "$d")" "$(jq -r .choice "$d")" --hash "$(jq -r .hash "$d")" --by orca-panel > /dev/null ;;
      ask) jq '{text, by: "orca-panel"} + (if .hashes then {hashes} else {} end)' "$d" > "$d.body"
           q event ask "$(jq -r .card "$d")" "$d.body" > /dev/null ;;
    esac
  done
}
