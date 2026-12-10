# Decision Queue

When several agent sessions work for you at once, the questions only you can answer pile up in different terminals. Decision Queue gives one hub session the job of collecting them. Each request becomes a card with its source, evidence and options. A tool puts the cards in a fixed order, and you get one card at a time in the terminal or in an Orca sidebar panel. Each submit runs exactly the target shown on that card, or goes to the session that owns it.

![The Decision Queue panel in Orca: a board of cards waiting for you, with one card open](assets/cover.png)

- **One card at a time.** The queue tool sorts cards into tiers: pinned, due soon, person waiting, session blocked, reopened, oldest. Every card gets a one-line reason for its place. You never get two decisions in one message.
- **A submit approves one target.** Each option has a SHA-256 hash. Right before anything runs, the hub compares the hash and the target's current value (PR head, list to delete, account) with what the card showed. If either changed, the hub stops instead of running.
- **Everything is recorded.** The queue lives in an append-only, hash-chained event log (`.decision-queue/events.jsonl`). Closing a screen or clearing an agent's context loses nothing. Items the hub handled without asking you (merged, noted, forwarded, dropped) keep their reasons, and you can pull any of them back.
- **The queue shrinks over time.** When you give the same answer to the same kind of card three times, the hub asks whether to make it a rule. Only a rule you submit lets it act on its own, and changes that go outside or cannot be undone always come back to you.

## Install

In Claude Code:

```text
/plugin marketplace add pghoya2956/decision-queue
/plugin install decision-queue@decision-queue
```

Then ask your hub session to "open the decision queue". The skill creates `.agent/decision-queue.toml` and the queue folder in your project.

The Orca panel is optional. Install it from a release tag, or from the folder Claude Code installed the plugin into (`~/.claude/plugins/cache/decision-queue/decision-queue/<version>`):

```bash
orca plugin install https://github.com/pghoya2956/decision-queue/tree/v0.5.0
```

Orca prints an approval fingerprint the first time, because the panel runs a worker (it reads workspaces, its own settings and shows notifications). Run the same command again with `--approve <fingerprint>` after reviewing it.

For Codex, the repository is also a Codex plugin (`.codex-plugin/plugin.json`). Codex sessions add items with `queue in`; the hub loop itself runs in Claude Code, because it relies on a background command that wakes the session.

## How it works

```mermaid
flowchart LR
  S[Agent sessions] -- queue in --> L[(events.jsonl)]
  W[Watch commands] -- new / changed --> L
  P[You] -- terminal reply --> H
  L -- queue wait wakes --> H[Hub session]
  H -- queue add / event --> L
  L -- queue order --json --> O[Orca panel]
  O -- queue submit --> L
  H -- run or hand off --> T[Target or owning session]
```

1. Sessions, watch commands and people add items. Each item gets one recorded outcome: merged into an existing card, handled by a rule, kept as a note, forwarded, asked back, or made into a card.
2. `queue order` computes the order from the card fields and the clock. Same cards, same time, same order.
3. You answer in the panel (the worker calls `queue submit`) or in the terminal (the hub records your words as `say` with the hashes it showed you).
4. The hub wakes on the new line, compares hash and target, then runs the one target or hands it to the owning session, and records the result with evidence.

The panel follows Orca's UI language (English, or Korean when Orca runs in Korean). You can override that with the Language setting. Card text is written by the hub in the language you use with it.

![Board in English](assets/screenshot-board.png)
![An open card with evidence and options](assets/screenshot-card.png)
![The panel in Korean](assets/screenshot-board-ko.png)

## Requirements

- [uv](https://docs.astral.sh/uv/) and Python 3.11 or later (the queue tool uses only the standard library)
- Claude Code for the hub session; Codex or other agents can add items
- Orca 1.4.248 or later for the panel (optional)

## Repository layout

| Path | What it is |
|---|---|
| `skills/decision-queue/` | The skill: `SKILL.md`, references and the queue tool `scripts/queue.py` |
| `orca-plugin.json`, `src/` | The Orca panel (worker and components panel) |
| `.claude-plugin/`, `.codex-plugin/` | Claude Code marketplace and plugin manifests, Codex plugin manifest |
| `evals/` | Behaviour evals for the hub, run with `claude plugin eval` |
| `.github/ISSUE_TEMPLATE/` | The bug report form |
| `examples/` | `make_demo.py` builds a demo queue; `examples/demo` is one, used by `panel.check.ts` |

## Development

The queue tool has its own regression tests:

```bash
uv run --no-project python skills/decision-queue/scripts/queue.py --self-test
```

The panel is checked with the Orca CLI. `orca plugin types` writes the type definitions into `.orca/` (git-ignored):

```bash
orca plugin types .
orca plugin test .        # src/*.test.ts(x): worker and panel, both languages
orca plugin validate .
orca plugin check .       # renders the scenarios in src/panel.check.ts (empty, demo, demo-ko)
```

The panel does not run the queue tool inside a project it finds, including this repository. To develop against your working copy, put the absolute path of `skills/decision-queue/scripts/queue.py` in the panel's "Queue tool path" setting.

To try the panel against a fresh queue:

```bash
uv run --no-project python examples/make_demo.py /tmp/dq-demo          # or --lang ko
orca plugin dev load .                                                # then add /tmp/dq-demo under "More project roots"
```

### Evals

`evals/` holds behaviour cases for the hub: each case builds a queue with the real queue tool (`fixture.sh`), gives the hub a prompt, and grades the transcript and the event log. They need `--scaffold` to run the fixtures, and Bash, Write and Edit for the hub:

```bash
claude plugin eval . --scaffold --allow-tools Bash Write Edit
claude plugin eval . --scaffold --allow-tools Bash Write Edit --case 'decision-queue-mismatch-halt'
```

A hub that arms its background wait keeps `claude -p` waiting until `timeout_seconds`; grading uses the record up to then. Fixtures use BSD `date -v` and `sed -i ''`, so they run on macOS.

## Threat model

Decision Queue is a workflow for collecting a person's decisions, not a security boundary. Agents running under the same account can read and write the queue folder, so a compromised agent can forge records, including lines that look like a person's submit. The hash chain in the event log catches mistakes and edits made outside the tool: `queue check` reports them, every read prints a warning, and every write is refused until the log is fixed. A line that is not a JSON object is reported the same way. The chain has no key, so it cannot stop a process that recomputes it, and `submit --by` names the caller without proving it.

Do not commit the queue folder (`.decision-queue/`). Someone else's log would arrive with cards that already look approved, so the tool refuses to write while git tracks any file in the queue folder.

What the tool does guard against is a repository you open or a settings value you did not mean to set:

- The panel never runs a queue tool found inside a queue project. It uses the `tool` setting, else this plugin from this repository's marketplace in the plugin caches (`plugins/cache/decision-queue/decision-queue/<version>`). A plugin of the same name from another marketplace is not used; put such a tool in the `tool` setting.
- Watch commands in `.agent/decision-queue.toml` run only after you approve them with `queue trust-watch` in your own terminal: it shows the commands and records them only when you type `yes`, and it refuses to run without a terminal, so an agent cannot approve them. Any change to a watch entry needs approval again. They get only PATH, HOME, LANG and the variables the settings name in `env`.
- Card ids, `queue_dir` and `ledger.open_items` cannot point outside the project, and the tool refuses to work when the queue folder or anything it writes or removes there is a symbolic link.
- The panel runs the queue tool from your home folder with `uv run --no-config`, so uv reads no settings from the project, and keeps its shared ssh connection socket in `~/.ssh`.
- SSH targets and option values from the panel or settings are checked before they reach a command line.

## Known limitations

- When Orca is paired with another Orca to show remote workspaces, `workspace.readContext` and `workspace.changed` may not follow the workspace in view, and `workspace.changed` can arrive without a `workspaceId` ([stablyai/orca#47227](https://github.com/stablyai/orca/issues/47227), [stablyai/orca#48366](https://github.com/stablyai/orca/issues/48366)). The panel works around it: a queue you pick under Other projects is remembered (also across reopening the panel) while the workspace id stays the same, with a dim line saying that Orca isn't reporting the workspace in view and, right under it, the other queues to move to. When the id really changes, the panel follows that workspace: its queue, or the no-queue screen, and the pick is forgotten. An event without an id makes the panel read the context again.
- The queue folder is local to the machine that holds it. Remote workspaces are read and written over SSH (the "SSH target for remote workspaces" setting).

## Contributing

Issues and pull requests are welcome. For a bug, open an issue with the bug report form: it asks for your OS, Orca version, agent and uv version. Leave private card text out of reports; a queue from `examples/make_demo.py` usually reproduces the problem.

Before opening a pull request, run:

```bash
uv run --no-project python skills/decision-queue/scripts/queue.py --self-test
orca plugin types . && orca plugin test . && orca plugin validate . && orca plugin check .
claude plugin validate .
```

Behaviour changes to the skill should come with an eval case in `evals/` or a self-test case in `queue.py`, and panel changes with a test in `src/*.test.ts(x)` in both languages when they add text.

## License

[MIT](LICENSE)
