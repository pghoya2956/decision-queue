# Changelog

## 0.4.0

The first public release. Decision Queue was developed inside a private plugin collection before; this repository is now its home.

- The skill, the queue tool and the Orca panel ship as one plugin, for Claude Code (`.claude-plugin`) and Codex (`.codex-plugin`), with an Orca manifest at the root.
- The queue tool stores English values (`choice`, `internal`, `done` and so on) and prints English. Logs written by earlier versions with Korean values are read as before, and their option hashes stay valid.
- Times use the machine's local time zone instead of a fixed one.
- The panel speaks English and Korean, following Orca's UI language, with a Language setting to override it. Worker messages and notifications follow the panel.
- The panel finds the queue tool in the `tool` setting, then inside the queue project (`skills/decision-queue/scripts/queue.py`, then the older path), then in the Claude Code and Codex plugin caches (`~/.claude`, `~/.claude-*`, `~/.codex`). Without it, the panel shows the two install lines.
- The panel remembers a queue picked under Other projects in its storage (new capability `storage:own`) and moves away from it only when the workspace id changes to one that matches another queue. A `workspace.changed` without an id makes it read the context again. Both work around paired Orca hosts that do not report focus changes.
- Queues without an event log are left out of Other projects.
- Fixed: the panel's Source section was always empty, because the worker read `context.quote` as a string instead of `{ text, link }`.
- `examples/make_demo.py` builds a demo queue, and `panel.check.ts` renders it in both languages.
- Four hub behaviour evals ship in `evals/`.
