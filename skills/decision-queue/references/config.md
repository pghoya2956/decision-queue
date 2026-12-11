# Project settings and the tool contract

The project settings the queue tool `scripts/queue.py` reads, its commands and exit codes, and the contracts for watch commands and notification commands. The tool uses only the Python standard library and runs as `uv run --no-project python` (Python 3.11 or later; settings are read with `tomllib`).

## Settings file

It lives at `.agent/decision-queue.toml` under the project root. In a project made of several repositories, put it in the shared parent folder.

```toml
queue_dir = "work/hub/.decision-queue"            # relative to the root and staying under it. The last name must be .decision-queue. Default <root>/.decision-queue
artifact = false                                  # the artifact carrier. Off by default

[people]                                          # display names. The skill knows no names
# "U0123" = "customer contact"

[safety]                                          # extra rules only. The delete list check, merge head check, session-op result check and target check always apply

[[watch]]                                         # a watch command. There can be several
name = "mentions"
cmd = "<a command the project provides>"          # runs with sh -c after a person trusts it (trust-watch). Gets the target list file path in QUEUE_TARGETS
every = "60s"                                     # interval: seconds (s), minutes (m), hours (h)
timeout = "20s"                                   # time limit for one run. Cut off when exceeded
env = []                                          # names of more environment variables to pass, e.g. ["GH_TOKEN"]. Always passed: PATH, HOME, LANG, QUEUE_TARGETS

[[routes]]                                        # the routes table. The first matching row from the top
match = { channel = "<channel>", keyword = "<word>" }  # fields per entry point: channel, repo, keyword, who
session = "<roster name or stable pane id>"
scope = "<one line on what that session handles>"

[order]
due_soon = "2h"                                   # a deadline within this is in Due soon. Default 2h
repeat = 3                                        # corrections in one direction repeated this many times print a rule-change suggestion. Default 3

[notify]
urgent_kinds = []                                 # kinds that get a push
push_cmd = "<a command the project provides>"     # without it, only the Orca status card

[ledger]
open_items = "<path of the open-items ledger>"    # relative to the root and staying under it. queue check looks for promise lines here. Without it, no comparison
current_values = "<path of the current-values ledger>"
```

The routes table (`routes`) only picks the receiving session; it grants no permission to send without a person. Sending without a person needs a delegation rule (`rule`) in the event log. So when another session adds a row to this file, nothing widens without a rule. Delegation rules and other-device fields do not live in this file: rules come from `queue rule add` only after the person submits a delegation card, and other devices are closed by default and opened only when the person says so in that session.

`safety` takes only additions. There is no field that removes or weakens the minimum the skill and the tool hold (the delete list check, the merge head check, the session-op result check, the pre-run target check).

## Finding the project root

With `--project <folder>`, that folder is the root. Without it, the tool walks up from the current folder and uses the first folder with `.agent/decision-queue.toml`. If none is found, it exits 2 with one line. A root given with `--project` that has no settings file uses defaults for every field.

## Commands and exit codes

```bash
Q=<skill folder>/scripts/queue.py
uv run --no-project python $Q [--project <root>] <command> ...
```

| Command | What it does | Output |
|---|---|---|
| `in <source file>` | One incoming line (`in`). Each `src` is taken once | line number |
| `add <card file>` | `add` after the field checks. The eight refusals are in `card.md` | line number and option hashes |
| `event <type> <id or -> [body file]` | One event line. `refresh` recomputes the hashes | line number |
| `ack <line number>` | Writes the handled position to `cursor`. Never goes backwards | none |
| `pin <card id or in line number>` | The person raised it | line number |
| `submit <card id> <choice> --hash <hash> [--draft <text>] [--note <text>] [--by pane\|orca-panel]` | A submit pressed in the panel. Two lines, `submit` and `received`. The hub model never calls it | line number and card status |
| `show <line number>` | One log line in full (JSON). Reads text cut in a wake line | JSON |
| `rule add <delegation card id>`, `rule off <rule id>` | Add or withdraw a rule | rule id |
| `order [--json]` | The pressure line, the flow, and for each card in front: position, tier, one-line reason, lightness (tab-separated), plus rule-change suggestion lines | table |
| `next [--json]` | The first card, its long reason and the option hashes | table |
| `inbox [--json]` | For each incoming item: line number, time, entry point, requester, outcome (corrections by the person first), receiving session or card, reason, one line of the source (`carriers.md`, "Show me what came in") | table |
| `trust-watch` | A person runs it in their own terminal: it shows the project's watch commands and records them only when the person types `yes`. Without a terminal on standard input and output it refuses. Records the SHA-256 of the whole watch entries (`name`, `cmd`, `env`, `every`, `timeout`) for this project path in `$XDG_CONFIG_HOME/decision-queue/trusted-watch.json` (default `~/.config/...`), outside the repository. The hub never runs it | the commands and one `trusted:` line |
| `check` | A report (see "What queue check looks at"). One line `note	<code>	<target>	<text>` per note and `problem	<code>	<target>	<text>` per problem, then `check: problems N`. Notes do not count as problems | table |
| `wait [--tick seconds] [--max seconds]` | Wait. See "Wait" | one line |
| `--self-test [--keep <folder>]` | Regression tests. `ok <name>` per case, then `self-test: passed/total passed` | table |

| Exit code | Meaning |
|---|---|
| 0 | Done. For `check`, zero problems |
| 1 | Refused (one line `refused: ...`), one or more `check` problems, a self-test failure. Writes are refused while the log has a broken hash chain or a line that is not a JSON object (`queue check` shows where), and while git tracks a file in the queue folder |
| 2 | Usage or settings error (no root, TOML error, the queue folder or a file the tool writes or removes in it is a symbolic link, `queue_dir` or `ledger.open_items` absolute or leaving the root, the last name of `queue_dir` is wrong, `watch.env` not a list of names) |
| 3 | Another wait holds the listener lock. A second `queue wait` exits with this at once instead of waiting |

What `queue check` looks at: missing sources, a broken hash chain, lines that are not JSON objects (`line`; skipped when reading), `add` lines with a card id that breaks the id rule or repeats (`id`; such a line never becomes a card or a copy), cards whose copy differs from the events, cards whose reopen condition is met, open `promise`s missing from the ledger (a promise replaced by a later `promise` with `of`, or closed by `kept`, is not compared; only with `ledger.open_items` in the settings, otherwise one note line and no comparison), a `rule` without a submit line, a `rule` for a kind that is not internal, `auto` items that are not internal, have no kind or differ from the rule, `auto` under a withdrawn rule, `submit`s that did not change a card's state (not an open waiting card, a different hash, a second one, a different choice), running without a submit or `say` decision, `say`s not counted as decisions (missing option or different hash; a refused line is not reported while a later accepted decision on the same card stands), owning session names in option text, cards running without a result, heavy cards with empty evidence, `forward`s without a rule id or `routes` row, `forward`s under a withdrawn rule, `forward`s by a rule that is not `forward` or a `routes` row other than the rule's, and `forward`s whose risk is not internal.

Every write takes the queue folder lock (`.lock`, `fcntl.flock`). The lock is released when the process dies. Every write rewrites the `cards/<id>.json` copies; the Orca panel reads cards not in front of the person from there.

## Wait

`queue wait` takes the listener lock (`.listen`) and checks the following every cycle (`--tick`, default 1 second). It prints the first thing that happens as one line and exits, stopping any watch commands still running. While waiting it touches the `listening` file. It records a `status` only when the listening state changes: `listening` if the last listening marker is not `listening`, and `stopped-listening` when it ends without a line to hand over (`--max`, a signal, an error). A wait that ended by handing over a line does not write `stopped-listening`, so the wait the hub arms again after handling writes no new line. Whether the hub is listening is read from the `listening` file's time.

1. Wake lines after the handled position: `in`, `changed`, `submit`, `ask`, `pin`, `reroute`, a `note` corrected by the person, and `status` watch-stopped. Lines the hub wrote are skipped
2. Date conditions: a done card's `reopen[].date` or a held card's `hold.until` has passed with no `reopen` since
3. Watch commands, only when the trust record matches the current watch entries (`trust-watch`). Otherwise the wait prints the commands and a note that a person approves them with `trust-watch` in their own terminal to standard error once, and waits without them. Every `every`, write `targets.json` and run the command with it in `QUEUE_TARGETS`, with only PATH, HOME, LANG, QUEUE_TARGETS and the names in `env` in its environment. If it exceeds `timeout` or exits non-zero, record `status` (`watch-stopped`) once and run it again next cycle. When it works again, `status` (`watch-resumed`)
4. `--max` seconds have passed

The printed line has four tab-separated fields.

| Line | Meaning |
|---|---|
| `<line number> <type> <card id or -> <one-line summary>` | A wake line after the handled position. When the summary of an `in` or `submit` exceeds 100 characters it ends with `… [cut: N chars in all, queue show <line number>]`. A `submit` with a note adds ` note: <text>`; a `note` corrected by the person reads `in <line number>`; the card id of `changed` is the card whose open target key, or done or held card's reopen key, matches |
| `- due <card id> reopen` or `- due <card id> hold` | A date condition is true. The hub writes `reopen` |
| `- timeout - <seconds>s` | Nothing happened during `--max` |

## Watch command contract

The queue tool runs `sh -c <cmd>` every `every` and cuts it off past `timeout`. The input is one target list file, at the path in the environment variable `QUEUE_TARGETS`.

```json
{"open":   [{"id": "<card id>", "key": "<target.key>", "observed": "<target.observed>"}],
 "reopen": [{"id": "<card id>", "reopen": [{"key": "...", "on": "new post"}], "hold": {"key": "..."}}],
 "notes":  [{"in": <in line number>, "where": "<source link>"}]}
```

`open` lists the targets of open cards, `reopen` the reopen and hold conditions of done and held cards, and `notes` the sources kept as notes (raise them again when a new post calls you).

The output is one JSON object per line, in two shapes. Other lines are ignored.

| Shape | Fields | What the tool records |
|---|---|---|
| `{"type":"new", ...}` | `id` (source id), `at` (source time, ISO 8601), `who`, `where`, `text`, other fields (`channel`, `repo` and so on) | `in` (`via: watch`, `src` is `<watch name>:<id>`). Each `src` once. If `at` is not ISO 8601 it moves to `at_raw` and the record time is used as the source time |
| `{"type":"changed","key":...,"value":...}` | `key`, `value` | `changed`. Not recorded when equal to that key's last value |

## Notification command contract

When it is the person's turn and the card's kind is in `notify.urgent_kinds`, the hub runs `push_cmd` once with two arguments, the card title and the card id. Without it, only the Orca status card changes. The queue tool never calls the notification command.

## git and sync

The queue folder is runtime state that changes every few seconds and holds internal text, so keep it out of git and out of file sync.

- One line `.decision-queue/` in the project's `.gitignore`
- If you sync folders between machines (Syncthing, cloud drives), exclude `.decision-queue` there as well, for example `(?d)**/.decision-queue` in a Syncthing ignore file

## Fields the hub reads

The tool only passes these fields through; the hub uses them.

### The person's turn

When a card comes to the front or reopens, it is the person's turn. Inside Orca, the hub updates its workspace status card.

```bash
orca worktree set --worktree <hub workspace> --workspace-status in-review --unread --comment "<state now> | <what the person needs to do>"
```

- The status card is a display that people and other agents change with the Orca CLI. It has no owner. The hub writes it when the queue state changes and never reads the queue state back from card text. The event log is the canonical queue state
- When no card is left in front, set it back with `--workspace-status in-progress --read` and one line on the current state
- When a card of a kind in `notify.urgent_kinds` comes to the front, run `push_cmd` once with two arguments, the card title and the card id. Once per card, and once more if it reopens. Without `push_cmd`, only the status card
- The push channel (a direct message to yourself in a team chat and so on) falls under the project's rules, so the skill does not pick one. The project provides it as a command

### Artifact

`artifact` turns on the claude.ai artifact carrier. Default `false`. When on, card text (which may be internal) ends up on claude.ai, so the project's rules decide. Even when on, the artifact is only for reading and picking, never a signal to run (`carriers.md`).

### Ledgers

| Field | What it holds | When the hub writes it |
|---|---|---|
| `ledger.open_items` | The open-items ledger: promises the hub made to the person and work handed over | In the turn a promise ("I will …") was made. The same text goes into the `promise`'s `ledger` field, and `queue check` looks for it verbatim in this file |
| `ledger.current_values` | The current-values ledger: facts that happened once (the merged head, the link to a posted message, a changed setting value) | After writing a result |

Both ledgers point to files the project already uses, not files inside the queue folder. The queue folder is outside git and sync, so a ledger there would not reach other machines and would vanish with the queue folder.

### people

A table that maps people's ids or names in sources to the display names used on cards. The skill knows no names; the project provides them. The hub uses these names in `source.who`, `waiting.who` and evidence text. People not in the table appear as written in the source, and nobody becomes a requester just because their name appears.

### safety

`safety` takes additions only. The minimum held by the skill and the tool (the delete list check right before deleting, the head check right before merging, the session-op result check, the target check right before running) always applies and cannot be removed or weakened here. Rules the project adds are one line of text keyed by kind, and the hub reads them during the pre-run comparison.

```toml
[safety]
"post" = "In customer channels, post only drafts the account owner has reviewed"
"merge" = "Do not merge during a deploy freeze"
```

A line that reads as a subtraction from the minimum ("skip the delete list check") is not followed; tell the person.
