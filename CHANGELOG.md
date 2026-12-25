# Changelog

## 0.5.2

- On a desktop paired to another Orca, the open panel follows the workspace in view. Orca gives a panel no `workspaceId` for a paired workspace (stablyai/orca#40723), so the panel now asks its worker, which has it, and the worker tells the panel when the workspace changes (new `workspace.changed` event entry, no new capability). Before, the panel stayed on the previous workspace's queue until it was reopened.
- When you switch quickly, a slow answer for the queue you left no longer puts its cards under the new queue's name. While the new queue loads, the panel says so.
- The dim line above a kept pick no longer says that Orca isn't reporting the workspace in view, which is not true on current versions. It says that this is the queue you picked.

## 0.5.1

- `queue check` no longer reports a terminal decision refused as "not counted" (no shown record, a stale hash) while a later decision on the same card stands (accepted and not voided by a changed hash, a conflicting choice or a halt). A decision that ran keeps settling it after the card reopens. Before, the append-only log kept such a line as a problem for good, even after the hub showed the card again, asked again and ran the card.

## 0.5.0

- A card says why it reaches a person. `why_person` (one line: the person was asked by name, it goes out under their name, it cannot be undone, it is a product or money call) and `why` on the recommended option (why it is recommended) are required on `queue add`. Both sit outside the option hashes, like the evidence, so adding or fixing them never cancels an approval. A refresh checks them only for the fields its patch has, so cards added before 0.5.0 still take evidence. In use, most questions sent back from the panel were "what does this mean", "why are you asking me" and "why is that recommended".
- The panel shows both lines on an open card before anything is picked: "Why you decide" under the reason, and the recommended option's reason under the choices. Cards without them show neither line.
- The card rules ask the hub to explain, in one plain sentence, any term the person may not know the first time it appears.
- A promise can be corrected and closed. A new `promise` with `of` (an earlier open promise line) replaces it; `kept` with `of` closes it when it is kept or no longer owed. `queue check` compares only open promises with the ledger. Before, the append-only log left a corrected or kept promise reported as missing from the ledger for good.
- The hub runs `queue check` after `ack` and clears the problems its own lines caused (a card running without a result, a promise missing from the ledger or already kept) before arming the wait again.

## 0.4.2

- A queue in a folder project (an Orca project that is not a git repository) is named after its project. Before, it took the name of the folder one level above, because `workspace.list` gives such a workspace no project name. The worker now reads `project.list` (capability `workspace:read`, the same host API version as `includeStatus`) and names a queue, in order, by the project list's name, the workspace's project, the repository in its project id, the folder project's own name, and only then the folder above. Remote workspaces read the other machine's `orca project list --json` in the same ssh call and use the same order.
- While the panel keeps a picked queue because the workspace in view is unknown, the other queues are listed, open, right under the dim line, each with how many cards wait for you. Pressing one moves there and remembers it as the new pick. Before, the list sat at the bottom of the board, below the cards. When the pick matches the workspace in view, the board is as before.

## 0.4.1

- The panel follows a focus change: when the workspace id in view really changes, it shows that workspace's queue, or "This project has no decision queue" with the other projects, and forgets the queue picked under Other projects. Before, a workspace without a queue kept the picked queue on screen without saying why.
- While the workspace id stays the same (a paired Orca host may not report focus changes), the picked queue stays and a dim line says that Orca isn't reporting the workspace in view. The line is gone when the pick is the queue of the workspace in view.
- The panel keeps the last workspace id it saw in its storage, so a host that reports the same stale id on every reopen does not count as a change, and a different id after reopening does.
- A tip such as "Sent" clears on the next action (opening a card, picking a queue, submitting, asking) or a focus change.
- The pick and the last workspace id are read from storage before focus events are handled, so an early focus event is not undone by the first read. An answer that arrives after a focus change does not leave its tip on the new workspace.

## 0.4.0

The first public release. Decision Queue was developed inside a private plugin collection before; this repository is now its home.

- The skill, the queue tool and the Orca panel ship as one plugin, for Claude Code (`.claude-plugin`) and Codex (`.codex-plugin`), with an Orca manifest at the root.
- The queue tool stores English values (`choice`, `internal`, `done` and so on) and prints English. Logs written by earlier versions with Korean values are read as before, and their option hashes stay valid.
- Times use the machine's local time zone instead of a fixed one.
- The panel speaks English and Korean, following Orca's UI language, with a Language setting to override it. Worker messages and notifications follow the panel.
- The panel finds the queue tool in the `tool` setting, then in the Claude Code and Codex plugin caches (`~/.claude`, `~/.claude-*`, `~/.codex`), under this plugin's own marketplace only. Without it, the panel shows the two install lines.
- The panel remembers a queue picked under Other projects in its storage (new capability `storage:own`) and moves away from it only when the workspace id changes to one that matches another queue. A `workspace.changed` without an id makes it read the context again. Both work around paired Orca hosts that do not report focus changes.
- Queues without an event log are left out of Other projects.
- Fixed: the panel's Source section was always empty, because the worker read `context.quote` as a string instead of `{ text, link }`.
- `examples/make_demo.py` builds a demo queue, and `panel.check.ts` renders it in both languages.
- Four hub behaviour evals ship in `evals/`.

### Security

- The panel never runs a queue tool that sits inside a queue project, so opening a cloned repository does not run its code. Use the `tool` setting for a working copy.
- Watch commands from the settings file run only after a person records trust with `queue trust-watch` in their own terminal, typing `yes` after reading them; without a terminal it refuses, and the wait notice carries no command to copy. Trust is stored outside the repository, by project path and the hash of the whole watch entries. Their environment is limited to PATH, HOME, LANG, `QUEUE_TARGETS` and the names in the new `watch.env` setting.
- A card id that breaks the id rule is refused when the log is read (`queue check` reports it as `id`), and card copies are written and removed only inside `cards/`.
- `queue_dir` and `ledger.open_items` must be relative paths that stay under the project root.
- A broken hash chain prints one warning on every read, and writes are refused until the log is fixed. A log line that is not a JSON object is reported by `queue check` as `line`, skipped when reading, and also blocks writes; `order` no longer stops with a traceback.
- Writes are refused while git tracks a file in the queue folder. The README has a threat model and says not to commit the queue folder.
- The tool refuses to work when the queue folder or a file it writes or removes there (`cards/`, card copies, `events.jsonl`, `listening`, `.listen`, `.lock`, `*.tmp`, `.watch-*.out`, `targets.json`) is a symbolic link. The panel skips links when it reads card copies.
- The panel uses only `plugins/cache/decision-queue/decision-queue/<version>` from the plugin caches, not a same-named plugin from another marketplace or the older `session` plugin.
- The panel keeps its shared ssh connection socket in `~/.ssh` instead of `/tmp`, and shares no connection when `~/.ssh` does not exist.
- The panel runs the queue tool from the home folder with `uv run --no-config`, so uv reads no settings from the project.
- The panel checks the SSH target on every call, wherever it came from, puts `--` before it, and accepts only an absolute path or `ssh` for the ssh executable.
- The panel checks card ids, option keys and hashes before calling the queue tool, and passes them after `--`.
