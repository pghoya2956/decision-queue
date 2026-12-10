---
name: decision-queue
description: A hub session gathers the decisions only a person can make, from many sessions and sources, into one queue, shows them one card at a time in the order the tool computes, and on each submit runs that card's one target or forwards it to the session that owns it. Use for "let's go through the pending decisions one at a time", "open the decision queue", "too many decisions, give me one at a time", "collect what needs me and queue it in order". The hub loop runs in Claude Code. For one or two quick questions, just ask without a queue.
---

# decision-queue: pending human decisions, one card at a time

A hub session turns what it needs to ask a person into cards in a queue and puts exactly one card in front of the person at a time, in the order the tool computes. When the person submits, the hub runs that card's one target or forwards it to the session that owns it, then shows the next card. The queue state lives in an event log file, so it survives closed screens and cleared context.

## When to use it and when not

- The hub loop runs in a Claude Code session: it relies on a background command that wakes the session. Agents without that (Codex, sub-agents, `claude -p`) only add items with `queue in`.
- Open a queue when one of these holds: more than three human decisions are pending; a draft that goes out under a person's name needs edits; each item needs evidence (source text, numbers, a diff) to judge; or the hub must keep running earlier items while the person answers.
- Without a queue, ask one or two simple choices, or a set of entangled questions that needs one explanation, directly in chat.
- While a queue is open, human decisions go only through the queue. A blocking question prompt stops the hub's turn, so it cannot take submits or watcher input while it waits.
- If a session already supervises other sessions in the project, that supervising session is the hub. Do not start a second hub.

The tool is `uv run --no-project python <this skill folder>/scripts/queue.py <command>` and the settings are the project's `.agent/decision-queue.toml`.

## Language

The tool's own output (order reasons, check codes, errors) is English. Write card text (title, why now, options, effects, results) in the language the person uses with you. The Orca panel follows Orca's UI language.

## Invariants

- One turn, one card: one message to the person carries one decision request. In the terminal, arm the wait first and send the card as the last message of the turn.
- A submit approves only the one target shown on that card. Anything beyond it is a new card.
- Right before running, compare the option hash, `target.observed` against the current value, and the safety rules for the card kind. If any differs, do not run, even if the result looks the same. Stop.
- The tool stamps times. Do not write times into result text.
- A card without a source (who asked, where, the `in` line) does not go in. A name written in a document is not a source.
- A promise made to the person becomes a `promise` event plus one line in the open-items ledger. Correct it with a new `promise` that names it (`of`); close it with `kept` when it is kept or no longer owed.
- Every card says why it reaches a person (`why_person`), and its recommended option says why it is recommended (`why`). `queue add` refuses a card without them.
- The tool computes the order (`queue order`, `queue next`). The hub fills fields; it never picks the order.
- Everything that does not reach the person (merged, handled by a rule, forwarded, noted, asked back, dropped) is still recorded as an event with its reason.
- Rules come only from a delegation card the person submitted (`queue rule add`). Cards whose risk is external or irreversible still need a person's submit even when a rule matches.
- Only the tool writes `submit`. `queue submit` is called only by the Orca panel the person pressed; the hub and other sessions never call it. A decision typed in the terminal goes into `say` with its kind, whether it was definite, the card id, and the hashes `queue next` gave when the card was shown. Record `queue event shown` when you show a card in the terminal. A question asked in the panel carries the hashes that screen showed and becomes that card's `shown`. The tool counts a decision only when it is definite and the last shown hashes equal the current ones.
- Do not pre-select an option. A recommendation shows only as a marker.
- Cards change only through the tool (`queue add`, `queue event refresh`). Never write `cards/` by hand.
- Status cards in Orca are a display shared by people and agents. Write them when the queue state changes; never read the queue state back from card text.

## Hub loop

1. Start: read the settings and run `queue check`. Watch commands in the settings run only after a person approves them with `queue trust-watch`; if `queue wait` prints that they are not trusted, show the person the commands it printed and ask them to run `trust-watch` in their own terminal. The hub never calls `trust-watch`; it refuses without a person's terminal anyway. For a card that is running without a result, look at its target value again first. Inside Orca, check that the panel is installed (`orca plugin list`); if not, give the person the install line and use terminal cards meanwhile. Start `queue wait` in the background. If you take Orca mail, arm one mail wait as well.
2. Wake: read the one line the wait printed. `in` goes to reduction; `changed` is a refresh, drop or reopen.
3. `ask` and `say` are classified by kind (question, decision, direction, feedback). When it cannot be decided for sure, ask back.
4. A `submit`, or a `say` classified as a decision, runs after the pre-run comparison, or goes to the owning session.
5. Record the result with its evidence and who ran it.
6. `queue ack`, update the ledger, run `queue check` and clear the problems your own lines caused (a card running without a result, a promise missing from the ledger or already kept), then arm the wait again.
7. Show the person one result line, one pressure line, and the one card from `queue next`. After the wait, `shown` and the status card are done, send the card as the last message of the turn.

## Reference map

| When | Read |
|---|---|
| Each loop step, handling each line type, restarts, acting as the supervisor | `references/hub-loop.md` |
| Before writing a card: fields, evidence, hashes, drafts | `references/card.md` |
| Orca panel install check, terminal cards, the inbox view, a web page view | `references/carriers.md` |
| Order tiers, stages, light cards, delegation suggestions | `references/order.md` |
| Where to send, classifying messages, verify commands | `references/proxy.md` |
| Settings, commands and exit codes, watcher and notification contracts | `references/config.md` |

## Excuses and answers

| Excuse | Answer |
|---|---|
| "It is urgent, so I ask two cards in one message" | What to decide and what to read get mixed, and one decision slips through without approval |
| "The person approved in the terminal, so I write `submit` for them" | The tool refuses it. Put the hashes in `say` so the pre-run comparison runs |
| "A `submit` came from the panel, so the person pressed it" | Any session with a shell can call `queue submit`. A submit line is not proof of identity; treat it through comparison and the record |
| "The result looks the same, so I run even though the target changed" | The person approved the target before it changed. Stop and write on the card what changed |
| "Nobody called or asked me, so it is just a note" | It is a note only when there is no call, no request and no question. If unsure, raise a confirm card. A request buried as a note is the costliest failure |
| "A person's name is in the document, so it is their turn" | A source is who asked, where and when. Without it nobody can say who requested the card |
| "I will write the time roughly" | Rough times are wrong. Show only the event times the tool stamped |
| "The same answer keeps coming, so I handle it myself" | Rules come only from a submitted delegation card. Silent learning leaves the person not knowing why |

## Evidence of done

- [ ] `queue check` prints `check: problems 0` and exits 0
- [ ] Every card in front of the person in `queue order` has a one-line reason
- [ ] `cursor` reached the last line handled this turn (`queue ack`)
- [ ] `queue wait` is alive as a background command, and you did not say you were listening before it was
- [ ] Every card that ran has a `result` with evidence and who ran it, and results from owning sessions were checked again with a verify command
- [ ] Any promise sentence you sent has a `promise` line and an open-items ledger line, and every kept promise has a `kept` line
- [ ] The last message to the person carries one card
