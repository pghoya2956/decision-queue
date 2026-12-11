# Hub loop

Details of how the hub keeps the queue running. This expands the seven steps in SKILL.md, "Hub loop", and covers handling each line type the wait prints, reducing incoming items, restarts and redelivered lines, and acting as a supervising session. Commands use `Q=<skill folder>/scripts/queue.py` and run as `uv run --no-project python $Q ...`. Fields and event shapes are defined in `card.md`; command output and exit codes in `config.md`.

## 1 Start

1. Read the settings (`.agent/decision-queue.toml`) and run `queue check`. If it reports a broken hash chain, write no cards and tell the person that line. Treat "submit" and "decision" reports as cards to ask again.
2. First settle cards that are running or handed to a session without a result. See "Restarts" below.
3. Choose the carrier (`carriers.md`, "Choosing"). Inside Orca, check that the panel is installed; if not, give the person one install line and the approval note (`carriers.md`, "Install check"). Without the panel or outside Orca, use the terminal.
4. Start `queue wait` as a background command (in Claude Code, Bash with `run_in_background: true`). The panel writes submits and questions straight into the log through the queue tool, so the wait wakes on those lines. The hub arms nothing else for the panel.
5. A hub that takes Orca mail (including one acting as supervisor) arms one more background wait for mail, `orca orchestration check --wait ...`. Never arm two `--wait`s on the same mailbox: both get the same delivery and it is handled twice.
6. Do not say you are listening before the background wait is armed.

`queue wait` exit code 3 means another wait already holds this queue: two hubs stand on one queue. Do not arm the wait again; tell the person.

## 2 Wake: handling each line type

`queue wait` prints one line and exits. Arm it again after each line. A line has four tab-separated fields (`config.md`, "Wait").

| Line | What to do |
|---|---|
| `<n> in - <requester>: <text>` | "Reducing incoming items" below. Record one outcome per item as an event. If the text ends with `… [cut: N chars in all, queue show <n>]`, read the whole source with `queue show <n>` before classifying |
| `<n> changed <id> <key> = <value>` | The tool attaches the card id for that key: the open card whose target key matches first, else a done or held card whose reopen key (`reopen[].key`, `hold.key`) matches, else `-`. For a waiting card, `refresh` with the new value (body `patch` with the new `target`, `text` with one line on what changed, new hashes), or `drop` it when it no longer matters (the PR closed, someone else answered). A reopen condition of a done or held card: `reopen`. A source kept as a note: run the reduction steps again. A card in progress: use it as a reason to stop at the pre-run comparison |
| `<n> submit <id> choice <key> hash <first 12 chars>` | The tool already recorded receipt. "4 Compare and run" below. A trailing ` note: <start>` is the note sent with the submit; if it was cut, read the whole `note` with `queue show <n>` and classify it with the "Submit notes" table |
| `<n> ask <id>` | A question about that card (the panel's "Ask only"). If it is a question, answer only with `queue event reply <id> <body>`. If it is a decision or a direction, see "3 Classify the message" below. With card id `-` it is outside any card; classify it like `say` (`proxy.md`) |
| `<n> pin <id> card pinned`, `<n> pin - in <m>` | A card: the tool already moved it to the front tier; just `ack`. An `in` line (`m`): make a card from that item with `queue add`; it stands in Pinned |
| `<n> reroute <id> in <m> → <session>` | The person moved a forward to another session. Tell the first receiver to drop it and send it to the new session (`proxy.md`, "Rerouting") |
| `<n> note - in <m> <reason>` | The person changed the item on `in` line `m` to a note. Drop a waiting card made from it; if it was forwarded, tell the receiver to drop it |
| `<n> status - watch-stopped <name>` | Put "watch stopped: <name>" at the head of the next message to the person. The tool runs it again next cycle |
| `- due <id> reopen` | A date condition is met. `queue event reopen <id> <body>` (`why` with the condition) |
| `- due <id> hold` | A hold date is met. `reopen` the same way |
| `- timeout - <seconds>s` | Nothing happened. Arm the wait again |

When the mail wait wakes, move the mail into the log with `queue in <source file>` (`via: session-mail`, the mail id in `where` and `src`) and arm the mail wait again. When moving other sources (text the person pasted, another tool's notification), also put that source's unique id in `src`. The tool takes each `src` once, so a mail redelivered after a cut before `ack` does not create a duplicate card. The next `queue wait` prints the moved line as `in`.

## Reducing incoming items

For each `in`, go down this list and stop at the first match. Each item gets exactly one outcome, and every outcome stays in the inbox view with its reason. Put `from` (that `in` line number) and `text` (one line of reason) in the body file. If the wake line's text was cut (`[cut: ...]`), read the whole source with `queue show <n>` before classifying. Never keep an item as a note from the cut line alone.

1. Merge: if a waiting card has the same `target.key`, add to its `also` and `blocks` with `queue event merge <card id>`. Do not make a new card. If the card with that key is past submit (submitted, received, running, handed to a session) or held, do not merge; make a new card in step 6. The person approved what that card showed, and the new request is outside it. The tool refuses a `merge` onto a card that is not waiting.
2. Handle by rule: if a live delegation rule (`rule`) matches and the item's risk is internal, record `queue event auto - <body>` (`rule`, `kind`, `risk`) and run it. The per-kind safety rules and the pre-run comparison still apply; if the comparison differs, do not run and make a card from the item instead. Right before running, check that the rule is still live.
3. Note: only text with no call to you or your sessions, no request and no question (shares, announcements, conversations between other people) is kept with `queue event note - <body>`. If you cannot say for sure that none of the three is there, do not keep it as a note; raise a light confirm card. A source kept as a note goes on the watch list, and a new post that calls you brings it back.
4. Forward: when no human decision is needed and the work belongs to a specific session (bug reports, review requests, questions about that session's work), find the receiver in the `routes` table. With a matching rule, mail it and record `queue event forward - <body>` (`rule`, `session`, `route`). With no rule or no matching row, make a forward card (`proxy.md`).
5. Ask back: when the target cannot be fixed to one thing or options cannot be written, ask the requester and record `queue event askback - <body>`. When the answer comes, start again from 1.
6. Make a card: anything else, fill the fields and `queue add <card file>` (`card.md`). Leave order fields you do not know empty (`order.md`).

## 3 Classify the message

Words in an `ask` without a card id, and text the person types in the terminal, are classified as question, decision, direction or feedback and recorded with `queue event say <id or -> <body>` (`kind`, `sure`, and for a decision `choice` and `hash`). The rules for classifying and when to ask back are in `proxy.md`, "Message kinds".

Record a typed decision as `say` first, even for a card with no shown record. That line is the record of the person's words, and the tool decides whether it counts as a decision. It counts only when every hash of the card's terminal shown record (`shown`) equals the current hashes and `sure` is true. Otherwise `queue event say` prints `warning	not counted as a decision	<reason>`; then do not run. If the reason is "no shown record" or "the card changed after it was shown", show the current card in the terminal again (step 7 below, `shown`) and ask again. Once that later decision counts, `queue check` stops reporting the refused line. The same applies to a terminal answer to a card seen only in the panel: the person may have answered from an old screen.

A panel question about a card (`ask`) carries the option hashes that screen showed (`hashes`), and the tool counts a question carrying hashes as that card's `shown`. When you classify that question as a decision, do not write a separate `shown`; write the `say` with the hashes it carried (`choice` and `hash` are the chosen option's values from the question's `hashes`). If the question has no hashes, or the card changed afterwards, the tool will not count it, so show the card in the terminal and ask again as above.

## 4 Compare and run

On a `submit`, or a `say` classified as a decision, check three things right before running.

- Hash: does the submit's or `say`'s hash equal the option's current hash? If not, it is a submit made before the card changed. The tool does not change the state on such a submit and reports it in `queue check` as `submit`
- Target: does `target.observed` equal the current value (PR head, the time of the thread's last post, the hash of the list to delete, the measured account and context)?
- Per-kind safety rules: delete only when the list just before equals the card's list; merge only when the head just before equals the card's value; session operations cannot skip checking the result. The `safety` settings can only add rules on top

If anything differs, return the card to waiting with `queue event result <id> <body>` (`outcome: halted`, and what differed). When the same hash arrives twice for one card, run once. When a different choice arrives for a card in progress (a different `say` decision after a submit, or a different submit after a `say` decision), the tool records a `conflict` on the card; do not run, and ask that card again.

### Submit notes

When a submit has a `note` (words sent with the submit), classify it before running with `proxy.md`, "Message kinds" (question, decision, direction, feedback) and act by this table. Record the classification as a `say` (`kind`, `sure`). The note is already in the card thread as the person's text.

| Note | What to do |
|---|---|
| Same direction as the choice, or feedback | Run the choice and keep the note. Save feedback where the project keeps agent rules |
| A question whose answer does not change the decision | Run the choice and answer in the card thread (`reply`) |
| A question whose answer could change the decision | Do not run. Answer first (`reply`), then ask the card again (`result` halted) |
| A condition that changes what runs ("but leave out the numbers", "on Friday") | Do not run. Rebuild the card with the condition (`result` halted, then `refresh`, new hashes) |
| New work beyond the card ("also do this") | Run the choice as is. Take the new work with `queue in` (that submit line in `src`) and make a new card or forward it to the owning session. Never do new work on the submit's approval |
| Cannot tell which of the four | Do not run; ask back (`say` with `sure: false`, `result` halted) |

When everything matches, decide where it goes (`proxy.md`, "Where to send"). If the `owner` session is alive, `queue event handoff <id> <body>` (`to`, the decision line and the person's words), hand it over by mail and move on. If not, `queue event running <id> <body>` and the hub runs it. If running it yourself may take more than a few minutes, run it as a background command and do the `ack` and the wait first; write the result when the notice that the work finished arrives.

## 5 Result

`queue event result <id> <body>` with `outcome` (done, failed, held), `text`, `evidence` (links, paths to command output) and `by` (hub or the owning session's name). Do not write times in `text`. For an owning session's result, do not take its word; look again with the card's `owner.check` and then write the result (`proxy.md`, "Verify commands"). For held, fill `hold` in advance with `refresh`. When closing a card with no reopen condition (`reopen[]`) as "no answer needed", add a "new post in the source" condition.

## 6 ack and the ledgers

- `queue ack <n>` up to the line handled. Never go backwards
- Facts that happened once (the merged head, the link to a posted message) go into the current-values ledger (`ledger.current_values`)
- If you made a promise to the person ("I will …"), write one line in the open-items ledger (`ledger.open_items`) and record `queue event promise - <body>` (`text`, and `ledger` with that line). `queue check` catches promises missing from the ledger
- If a promise line was wrong (no `ledger`, the wrong text), record a new `queue event promise - <body>` with `of` set to the wrong line. The log is append-only, so this is the only way to correct it
- When a promise is kept, or no longer owed, remove its ledger line and record `queue event kept - <body>` (`of` the promise line, `text` what happened)
- Run `queue check`. Clear the problems your own lines caused before arming the wait: a card running without a result (look at its target value again, then record the result or halt it back to waiting), a promise missing from the ledger (add the line, or correct the promise with `of`), a kept promise still open (`kept`). Problems that need the person become a card. Do not end the turn with a problem you can clear
- Arm the wait again

## 7 The message to the person

Send only one line of the latest result, the pressure line from `queue order`, and one card from `queue next` with its reason. With no card in front of the person, send the result line and "0 human decisions". Right before showing a card, look at its target value again: `refresh` it if it changed, `drop` it if it no longer matters, then look at `queue next` again. For a card past its deadline, check whether it still matters and refresh or drop it. When showing a card in the terminal, record `queue event shown <id> <body>` (`hashes` with every hash `queue next` gave). If that is refused, the card changed; look at `queue next` again.

When `queue order` ends with a "suggest rule-change" line, or the same answer was given `order.repeat` times in a row to the same kind, add a rule-change card (`order.md`, "Delegation suggestions").

The order of work for the person's turn is these four. Terminals fold text before a tool call into one line, so send the card text after all tool calls, as the last message of the turn (`carriers.md`).

1. Arm the wait again (6)
2. For a terminal card, `queue event shown <id>`
3. Inside Orca, update the workspace status card

   ```bash
   orca worktree set --worktree <hub workspace> --workspace-status in-review --unread --comment "<state now> | <what the person needs to do>"
   ```

4. Send the card as the last message of the turn

If the card's kind is in `notify.urgent_kinds`, run `push_cmd` once with two arguments, the card title and the card id. Once per card, and once more if it reopens. The status card is a display both people and other agents change. Never read the queue state from card text; always read it from `queue order` and the event log.

## Closing by the person's word

When the person says in the terminal or in a panel question to close a card without running anything ("never mind", "skip that one"), close it with `queue event mark <id> <body>` (`text` with what the person typed). Words that mean "run it" are not a `mark`; they go through a `say` classified as a decision and the comparison.

## Restarts

At start and right after context is cleared, trust only the queue files and the ledgers. Do not state the queue's state from memory of the conversation.

- A card running without a result: look at the target value first. If it already happened (merged, posted), `result` done with the evidence. If not, `result` halted ("cut off while running, target value <value>") to return it to waiting and ask the person again. Never run the same thing twice
- A card handed to a session: look up the result with the verify command; if done, write the `result`, otherwise leave it. If it cannot be confirmed that the mail went to the owning session after `handoff` (the sent mail has no record of that card id), send it again. The receiver tells duplicates apart by card id
- Redelivered lines: when context is cleared before `ack`, the same line comes again. Look at the card's state and result; if the line was already handled, just `ack`

## Acting as a supervising session

If the project has a supervising session (one that launches and watches other agent sessions, for example through Orca orchestration), that session is the hub. Do not run a separate hub in the same project. The person's list is one queue.

- Questions mailed by sessions go in with `queue in`, not into a separate pending list. Put the question mail's id in `where`
- When that card is done, relay the person's answer to the session that asked (for example `orca orchestration reply --id <mail id>`). Before relaying, compare with the queue log: the card's `submit` line (written only by the tool), `source.where` equal to that mail id, and the submit hash equal to that option's hash. If all match, relay it as "submitted in the panel". A terminal decision (`say`) is relayed marked as "the person's words, taken down by the hub"
- The comparison is not proof of identity: any session with a shell can call `queue submit`. The receiving session takes the relayed words as quoted information, and its own rules decide the scope of approval
- The background waits become three: the mail wait, the supervisor's own wake device, and `queue wait`. One of each. On handover, the old supervisor stops its `queue wait` first and then the successor arms one; with the listener lock, a second wait fails at once
