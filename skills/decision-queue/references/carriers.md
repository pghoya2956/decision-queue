# Carriers

A carrier is the window that shows the queue to the person. The event log holds the queue state, so switching or closing a carrier leaves the queue and the watchers running. There are two: the Orca sidebar panel and the terminal. When the project settings turn it on, a read-only claude.ai artifact is added.

## Choosing

| Carrier | Use it when |
|---|---|
| Orca sidebar panel | The default when the hub runs inside Orca and the panel is installed. Board, evidence, options, a note with the submit and questions all in one place |
| Terminal | Always available. Outside Orca, without the panel, or when the person prefers the terminal |
| Artifact | Only with `artifact = true` in the settings. For a person away from the desk who only reads and picks |

The terminal stays live while the panel is in use. The hub takes and handles whatever the person types there.

## Orca sidebar panel

The panel is the Orca plugin "Decision Queue", at the root of the plugin this skill ships in (`orca-plugin.json`, `src/`). Its worker treats the Orca workspaces that have `.agent/decision-queue.toml` as queue projects. When a queue log changes it reads `queue order --json` and the `cards/` copies and draws the queue of the project in view. The person's choice is recorded by the worker with `queue submit --by orca-panel` (a note goes with `--note`), and a question about a card with `queue event ask` (with the `hashes` that screen showed). The hub's `queue wait` wakes on those lines. The hub never opens, closes or writes to the panel.

### Install check

Check at the start of every hub loop. Inside Orca (the `ORCA_WORKSPACE_ID` environment variable is set), ask which plugins are installed:

```bash
orca plugin list --json | jq -r '.result.plugins[] | select(.pluginKey | endswith("decision-queue")) | [.pluginKey, .status] | @tsv'
```

- A line with status running or enabled: the panel is the carrier. Add one line to the first message: "Cards are in the Decision Queue panel in Orca's right sidebar"
- A line that is disabled: give the person the line `orca plugin enable <plugin key>` and use the terminal meanwhile
- No line: give the person one install line and the approval note, and use the terminal meanwhile. This is one line at the head of the first message, not a card

The install line is one of these. The hub never runs the install or the approval for the person. The panel is a plugin that runs code (trusted-worker, with workspace:read, settings:own and notifications:show), so Orca first prints an approval fingerprint, and the person reviews it and runs the command again with `--approve <fingerprint>`.

```bash
# from the installed plugin folder (fill in the absolute path: two levels above this skill folder)
orca plugin install <plugin folder>
# pinned to a release tag
orca plugin install https://github.com/pghoya2956/decision-queue/tree/<tag>
```

### The workspace in view and other machines

The panel picks the queue of the workspace in view. It uses both the workspace id the panel received and the one the worker reads itself, and also matches by path, not only by project id. Whether a workspace is on this machine is decided only by the ids in the local workspace list, so even when two machines use the same path, another machine's workspace matches that machine's queue. When no queue matches, the empty screen shows "Workspace in view: <id>" dimmed below. If the person says the queue does not show, ask for that line to find the cause. When two worktrees of one project both have queues, the worktree folder name is added to the name; if they still clash, the machine (SSH target, or "this machine") and then the path are added.

Workspaces attached from another machine's Orca call the queue tool on that machine only when the panel setting "SSH target for remote workspaces" (a host name from `~/.ssh/config`) is set. Viewing a remote workspace with this value empty shows an input field on the panel's empty screen; saving searches again at once. A change made in Settings applies at the next refresh (2 seconds).

### Reminders

When a card stays in front of the person longer than the panel setting "Remind after (hours)" (default 4, 0 turns it off), the panel worker shows a desktop notification again, once per card. A card is in front since it reopened, else since it was added. A card with a deadline (`due.at`) is notified once after the deadline passes. Reopened cards and changed deadlines count anew. Notices for one queue are combined. What was notified is kept in worker memory, so restarting Orca or the plugin can ring once more. The hub sends no notifications of its own.

### Updating

Orca copies a plugin's files when it installs it. To update the panel after a new release, run the install line again. The installed copy cannot find the queue tool from its own location, so on the machine holding the queue it looks, in order, at (1) the panel setting "Queue tool path", (2) the plugin caches of Claude Code and Codex (`~/.claude`, `~/.claude-*`, `~/.codex`): the highest version of this plugin from its own marketplace (`plugins/cache/decision-queue/decision-queue/<version>`). A plugin of the same name from another marketplace is not used. It never runs a copy inside the queue project on its own, because opening a cloned repository must not run code that came with it; a person who wants such a copy puts its path in the setting. If none is found, the panel shows the two install lines. If the person reports that, tell them to install the plugin or put the absolute path of the queue tool in the setting.

### What comes from the panel

| What the person did | Record | The wake line the hub gets |
|---|---|---|
| Picked an option and submitted | `submit` (`by: orca-panel`) and `received`. With a note, `note` | `<n> submit <id> choice <key> hash <first 12 chars>` |
| "Ask only" | An `ask` on the card (`by: orca-panel`, `hashes`) | `<n> ask <id>` |

The submit hash is the hash of the chosen option from `order --json`; the panel never computes hashes. When a question about a card is a decision, the tool counts the hashes carried by that question as the card's shown record (`hub-loop.md`, "3 Classify the message").

While the hub handles an earlier card nobody is listening, so the panel shows "The hub is not listening right now" and "Recorded … picks it up when it next wakes". When the next wait is armed it takes the waiting lines in order. So run long work as a background command and arm the wait first.

### Other machines

Queue folders are not synced between machines. When the person attaches this machine's workspace from another machine's Orca, install the panel there too and set "SSH target for remote workspaces" to this machine's SSH host name. The panel reads and writes over SSH on the machine that holds the queue. The hub has nothing to do.

## Terminal

Send the one card from `queue next` in one message. Arm the wait again, record `queue event shown <id>` (with the `hashes` `queue next` gave), update the Orca status card, and then send the card as the last message of the turn. Terminals fold text before a tool call into one line, so a card written before a tool call goes unseen. One card per message.

The message is one result line, one pressure line, then the card. Inside the card follow the order in `card.md`, "Layout of one card" (why now and why you → what to approve → evidence → options with the reason for the recommendation); previews are listed as paths only.

```text
Just now: PR merge card done (run by the hub, evidence link)
pressure: 3 decisions only a human can make, 2 sessions blocked, 1 people waiting (longest 40m)

[1/3 Due soon] Confirm the config value before the deploy
Why now: 1h 30m left until the 19:05 deploy. The deploy session is blocked waiting for this decision.
Why you: the customer asked you to pick the value.
Request: customer contact, chat://support/123, 16:55
Approve: deploy with config value A (target deploy#42, seen value o1)
Evidence
  checked: reproduced with A on staging (local command, 17:35)
  unknown: effect on production traffic (no metrics access)
  source: "Please set it to A before the deploy"
  preview: captures/deploy-42.png
  past decisions: same target on 11/30 "hold"
Options (recommended a: A passed on staging and B has no test yet)
  a Go: deploy as is
  b Hold: put off to next week
How to answer: "a", "b", or a question
```

The hub classifies what the person types (`proxy.md`, "Message kinds"). For a decision, put the card id and the hashes `queue next` gave when the card was shown into `say`. The tool counts it as a decision only when the card's last `shown` hashes equal the current ones. If the card was refreshed after it was shown, show the changed card and ask again. If decisions for two cards are mixed in one message and you cannot tell which is which, ask back.

While the panel is in use, do not repeat the whole card in messages to the person: send one result line, one pressure line and "Next card: <title> (panel)". If the person answers that card in the terminal, show the card in the terminal as above (`shown`) and ask again.

### "Show me what came in"

When the person asks to see what came in, send `queue inbox` in time order in one message. Each line is the line number, time, entry point, requester, outcome (new card, merged, by rule, forwarded, noted, asked back, dropped, corrected by the person), the receiving session or card, the reason and one line of the source. If the person asks to filter by outcome, show only that outcome.

```bash
uv run --no-project python $Q inbox            # one tab-separated line each
uv run --no-project python $Q inbox --json     # every field
```

When the person corrects a line, the hub records it as an event. Putting it in front: `queue pin <in line>`. Sending it to another session: `queue event reroute - <body>` (`from`, `to`). Keeping it as a note: `queue event note - <body>` (`from`, `by: "me"`). This message is a list, not a card, so the one-card-per-turn rule does not apply. Send the next card in the following turn.

## Artifact

Only with `artifact = true`. Card text (which may be internal) ends up on claude.ai, so the project's rules decide whether to turn it on; it is off by default. Publish the card data from `queue order --json` and `queue next --json` as a read-only artifact. When the person reads it there and tells the terminal what they picked, the hub shows that card in the terminal (`shown`), gets a confirmation, records it as a `say` classified as a decision and runs the same pre-run comparison. The tool cannot know whether the artifact's card matches the current card. Artifact comments do not reach the local session, so they are never a signal to run.
