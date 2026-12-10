# Card and event format

The contract read by the queue tool `scripts/queue.py`, the hub and the Orca panel. The tool accepts and refuses by this document, and `--self-test` guards its edges.

## Queue folder

```text
.decision-queue/
  events.jsonl      the canonical record. Append only
  cursor            the handled position (line number)
  listening         the listening marker. queue wait touches it while waiting; the panel reads its age
  targets.json      the watch target list. queue wait writes it before running watch commands
  cards/<id>.json   card copies. Only the tool writes them; the panel reads cards that are not in front
  .lock, .listen    the write lock and the listener lock (fcntl.flock). Released when the process dies
```

The event log is canonical. The tool rebuilds each card's state, result and order from the events. `cards/<id>.json` is a copy the tool rewrites on every write; the hub never edits it. If a copy differs from the events, `queue check` reports it.

## Card fields

The hub fills a JSON file and adds it with `queue add <card file>`. To change it, `queue event refresh <id> <body file>` with a body shaped `{"patch": {<fields to change>}, "text": "<one line on what changed>"}`.

| Field | Meaning | Who fills it |
|---|---|---|
| `id` | Lowercase letters, digits and hyphens; starts with a lowercase letter or digit | hub |
| `kind` | One of `post`, `forward`, `merge`, `delete`, `session-op`, `choice`, `todo`, `confirm`, `rule-change` | hub |
| `risk` | `external`, `irreversible` or `internal`. Never lighter than the kind's default (table below) | hub |
| `title` | What is being decided | hub |
| `why_now` | Who waits and what is blocked. Outside the hash | hub |
| `why_person` | One line on why a person decides this and the hub cannot (the person was asked by name, it goes out under their name, it cannot be undone, it is a product or money call). Required on `queue add`. Outside the hash | hub |
| `source` | `who` (who asked), `where` (source link or session mail id), `via` (`watch`, `session-mail`, `hub-question`, `human`), `in` (the `in` line this card came from), `at` (source time) | The tool copies `at` from the `in` line; the hub fills the rest |
| `also[]` | `source`s of other requests about the same target merged into this card | hub (`merge`) |
| `waiting` | The person waiting for the answer, `who` and `since`. People only, not sessions | The tool copies `since` from the `waiting.in` line (else the `source.in` line) |
| `blocks[]` | Sessions or tasks stopped until this decision | hub |
| `due` | `at` (the time that would be missed, ISO 8601), `what` (that event), `from` (the source phrase) | The model reads it from the source. The tool checks only the form and that it is in the future |
| `options[]` | `key`, `label`, `effect` (one line on what choosing it does), `recommended` (true marks the recommendation), `why` (on the recommended option, one line on why it is recommended; required there, outside the hash), `draft` (a draft per option). Never put the owning session's name in `effect` or `draft` | hub |
| `payload` | The text or command that will run as is, the list to delete. A rule-change card carries the rule in `payload.rule` (`kind`, `when`, `route`, `option`). `option` is the key of the option that sets the rule, and it becomes a rule only when the person submits that option | hub |
| `target` | `key` (a canonical name for the same target), `value` (the shown value), `observed` (what was seen when the card was written: PR head, the time of the thread's last post, a list hash, the measured account and context), `open` (true when the target is not yet fixed to one thing) | hub |
| `owner` | `name` (a roster name or a stable pane id, never a terminal handle), `scope`, `check` (an observation command that verifies the result). Not shown to the person | hub |
| `hold` | Hold condition: `until` (a date) or `key` (a target change) | hub |
| `reopen[]` | Reopen conditions: `{"date": ISO}`, `{"key": target key, "on": "new post"}`, `{"key": ..., "on": "head change"}` | hub |
| `context` | `quote` (source excerpt and link), `checked[]` (`fact`, `how`, `at`), `unknown[]` (what could not be checked and why), `preview[]` (evidence previews). Outside the hash | The tool stamps `checked[].at` when it takes `add` or `refresh`; the hub fills the rest |
| `history[]` | Past cards with the same `target.key` or the same `source.who` (title, chosen option, result, time). The three most recent. Outside the hash | tool only |
| `hashes` | SHA-256 per option | tool only |

Position, tier, reason and lightness are not stored on the card. The tool computes them on every read from the fields and the current time.

## Default risk by kind

Risk grows internal < irreversible < external. A kind whose default is internal can be written heavier; a kind whose default is not internal is written only at its default. A card that costs money is irreversible.

| Kind | Default risk | Can it become a delegation rule |
|---|---|---|
| `post` | external | no |
| `delete` | irreversible | no |
| `merge` | irreversible | no |
| `forward`, `session-op`, `choice`, `todo`, `confirm`, `rule-change` | internal | yes (a rule-change card is itself the delegation card) |

A light card: `risk` internal, a recommended option, and `target.open` not true. External, irreversible and rule-change cards are always heavy.

Queues written by versions before 0.4.0 stored these values in Korean. The tool maps them to the English values when it reads the log or takes input, and keeps the hashes of those older cards unchanged.

## What `queue add` refuses

If any of these holds, it prints one line `refused: <reason>`, exits non-zero (1) and writes nothing.

1. Form: `id` is not a string, breaks the rule (a trailing newline included) or already exists; `kind` is not in the list; `options` is empty or has duplicate keys; `waiting` has no `who`; `reopen[].date` or `hold.until` is not ISO 8601
2. Missing source: any of `source.who`, `source.where`, `source.in` is missing, or `source.in` is not an `in` line
3. A waiting card with the same `target.key` exists: send it to `merge`. A card past submit (submitted, received, running, handed to a session) or held already has its approval scope fixed, so a new request with the same key is not refused; it becomes a new card
4. The owning session's name (`owner.name` and the settings' `routes[].session`) appears as a word in `options[].effect`, `options[].draft` or `payload`. Words are matched on letter, digit, `_` and `-` boundaries, so `ui` inside `build` does not count
5. A `risk` lighter than the kind's default
6. `due.at` is not ISO 8601 or already passed
7. External or irreversible with both `context.checked` and `context.unknown` empty
8. `source.via` is not `human` and `context.quote` is missing
9. `why_person` is missing or blank, or the recommended option has no `why`

The `patch` of `queue event refresh` takes only the fields the hub fills (`kind`, `risk`, `title`, `why_now`, `why_person`, `also`, `waiting`, `blocks`, `due`, `options`, `payload`, `target`, `owner`, `hold`, `reopen`, `context`) and refuses the rest (`id`, `source`, `history`, `hashes`, and what the tool builds from events: `status`, `submit`, `submits`, `say_decision`, `conflict`, `pinned`, `result`, `thread` and so on). Such fields in a `refresh` line inserted outside the tool are ignored when the state is rebuilt. The same checks apply (except 2 and the source fields), the deadline check in 6 runs only when the `patch` has `due`, and 9 runs only for the fields the `patch` has (`why_person`, `options`), so cards added before 0.5.0 without these fields can still take evidence, so evidence can still be added to a card past its deadline. If `patch.waiting` has no `since`, the tool copies it from the `waiting.in` line (else the `source.in` line).

Every write first computes the new state and view files; if that breaks, the line is not written and the write is refused. This keeps a broken line out of the canonical record, where it would stop the whole queue.

## Card states and transitions

```text
waiting ─ask/reply─ waiting
waiting ─submit→ submitted ─received→ received ─running→ running ─result→ done | failed | held
                                                └handoff→ handoff ─result→ done | failed | held
result(halted) → waiting        mark → done (closed by the person's word in the terminal)
done | held ─reopen→ waiting (reopened)      waiting ─refresh→ waiting      waiting ─drop→ dropped
```

| State | Built from |
|---|---|
| waiting | `add`, `reopen`, a `result` with `outcome` halted |
| submitted | `submit` |
| received | `received` after `submit` |
| running | `running` |
| handoff | `handoff` |
| done, failed, held | a `result` with `outcome` done, failed, held. `mark` is done |
| dropped | `drop` |

Only waiting cards stand in front of the person (`queue order`).

`queue event` takes only transitions that fit the card's state and refuses the rest.

| Event | Accepted states |
|---|---|
| `running` | submitted, received. A waiting card only when it has a `say` decision (`kind: decision`, `choice`, `hash`) |
| `handoff` | submitted, received, running. A waiting card only with a `say` decision |
| `result` | running, handoff. `outcome` halted (the pre-run comparison differed) also from submitted, received |
| `mark` | waiting, submitted, received |
| `reopen` | done, held, failed |
| `refresh` | waiting |
| `merge` | waiting. Never merge into a card past submit; a new request about the same target makes a new card |
| `shown` | waiting |
| `drop` | waiting. Dropping only a `from` (an `in` line) without a card does not depend on state |

A `say` decision (`kind: decision`) becomes the card's decision only when all four hold: `sure` is true; `choice` is a current option key of a waiting card; `hash` is that option's current hash; and the card's last `shown` hashes all equal the current ones. If `sure` is false or missing, the line stays as an ask-back, does not count as a decision and is not reported. If anything else is off, the line stays, does not count, and `queue check` reports it as `decision`. A card in an older log with no `shown` does not count either. A panel question (`ask`) on the card carrying `hashes` is that card's last `shown`. When a `refresh` changes that option's hash, the decision is cleared, and only a decision after the changed card was shown again (`shown`) is taken. When `queue event say` does not count a decision, it also prints one line `warning	not counted as a decision	<reason>`.

A `submit` line is the fact that the person pressed, so it always stays. Only a submit to a waiting card with an option's current hash changes the card's state. Any other submit leaves the state alone and `queue check` reports it as `submit`: the card is not open and waiting (done, dropped and so on), the option does not exist, the hash differs from the option's current hash (a submit after the card changed), a second submit of the same hash to the same card (it runs once), or a choice different from the one in progress. The choice in progress is the submit of a card in progress, or a `say` decision on a waiting card. When a different choice arrives, the card gets a `conflict`, and on a waiting card that `say` decision is cleared so neither runs. Likewise a definite `say` decision for a different choice on a card in progress from a submit also leaves a `conflict`. The hub does not run and asks that card again. An accepted submit or `say` decision clears `conflict`. A `result` halted and a `reopen` clear the card's submit, `say` decision, `conflict` and `shown`. Running without a submit or a `say` decision (`running`, `handoff`, a `result` other than halted) is reported by `queue check` as `no-submit`.

## Event log

`events.jsonl` holds one JSON object per line and is append only. On every line the tool sets `type`, `at` (the tool's clock, ISO 8601 to the second with the local offset) and `prev` (the SHA-256 hex of the previous line's raw bytes, `null` for the first line). Line numbers start at 1. A body file the hub passes to `queue event` is a JSON object whose fields go into the line as they are; the tool overwrites `type`, `at`, `prev` and `id`.

| Type | Written by | Meaning and fields |
|---|---|---|
| `in` | tool (a watcher's `new`), hub (`queue in`) | An incoming item. `in` holds `who`, `where`, `at` (source time), `via`, `text`, `src` (source id; each `src` is taken once) |
| `changed` | tool (a watcher's `changed`) | A watched target's value changed. `key`, `value` |
| `add` | hub (`queue add`) | A new card. `card` holds the whole card (with the tool-stamped `source.at` and `checked[].at`) |
| `refresh` | hub (`queue event refresh`) | Changes a card. `patch` (fields to change), `text` (one line on what changed). The tool stamps `context_only` |
| `merge` | hub | Merges `from` (an `in` line) into this card. `also`, `blocks`, `text` |
| `auto` | hub | Handles `from` by a rule. `rule` (rule id), `kind` (the item's kind, required), `risk`, `text`. The tool refuses it when `kind` is missing, differs from the rule's kind, or differs from the kind written on the `in` line |
| `askback` | hub | Asks `from`'s requester back. `text` |
| `drop` | hub | Drops a card or `from`. `text` |
| `note` | hub | Keeps `from` as a note. `by: "me"` when the person corrected it (in the terminal). `text` |
| `forward` | hub | Sends `from` to a session by a rule. `rule` (rule id), `session`, `route` (the matching `routes` row, from 0), `risk` (internal if missing), `text`. The tool refuses it when the rule or row does not exist, the rule's kind is not `forward`, the rule has a `route` and this is another row, or the risk is not internal |
| `reroute` | hub (the person's words) | The person moved a forward to another session. `from`, `to` |
| `pin` | hub (the person's words, `queue pin`) | The person raised it. A card id or a reduced `in` line (`from`) |
| `ask` | Orca panel (`queue event ask`) | The person's question about a card. `text`, `hashes` (every option hash that screen showed, when present). A question on a waiting card carrying hashes becomes that card's `shown` |
| `submit` | tool only (`queue submit`, called by the Orca panel) | `choice`, `hash`, `draft` (a draft the person edited), `note` (words sent with the submit; kept in the card thread as the person's text), `sent_at` (when it was sent), `by` (`orca-panel`; older logs have `page`, `pane`) |
| `received` | tool only | Receipt of a submit or question. `of` (the received line number) |
| `shown` | hub | A card was shown in the terminal. `hashes` (every option hash `queue next` gave when it was shown). The tool refuses it when they differ from the current hashes, and fills in the current hashes when it is left out |
| `say` | hub | A classified terminal message or panel question. `kind` (`question`, `decision`, `direction`, `feedback`), `sure`, and for a decision `choice` and `hash` (the values `queue next` gave when the card was shown) |
| `reply` | hub | The hub's answer to a question on a card. `text` |
| `running` | hub | The hub started running it; the pre-run comparison result. `text` |
| `handoff` | hub | Handed to the owning session. `to`, `text` (the decision line and the person's words) |
| `result` | hub | `outcome` (`done`, `failed`, `held`, `halted`), `text` (no times), `evidence`, `by` (who ran it) |
| `mark` | hub | Closes a card without running, on the person's words in the terminal. `text` |
| `reopen` | hub | A reopen condition became true and the card opens again. `why` |
| `rule` | tool only (`queue rule add`) | Adds a rule. `rule_id`, `rule` (`kind`, `when`, `route`, `option`), `submit` (the delegation card's submit line). Only when the delegation card's accepted submit (the one that changed its state) is the `rule.option` option and its hash matches. A submit after the card closed by `mark` or halted, or one that changed no state, is not used. One rule per delegation card, and a dropped delegation card is refused |
| `unrule` | tool only (`queue rule off`) | Withdraws a rule. `rule_id` |
| `promise` | hub | A promise the hub made to the person. `text`, `ledger` (the line written in the open-items ledger). With `of` (the line number of an earlier open promise) it replaces that promise, for example to add a missing `ledger` |
| `kept` | hub | Closes a promise: kept, or no longer owed. `of` (the promise line number), `text` (what happened). Remove its ledger line in the same turn. `queue check` compares only promises that are neither replaced nor kept |
| `status` | tool only | `what`: `listening`, `stopped-listening` (only when the listening state changes, `config.md`, "Wait"), `watch-stopped`, `watch-resumed` (older logs have listening pairs written on every wait, and page opened, page closed). `name` (watcher name), `text` |

`queue event` does not take `submit`, `received`, `status`, `rule`, `unrule`, `in`, `changed` or `add`. The first five are tool-only kinds (this closes the path for a model to invent a person's approval); the last three have their own commands (`queue in`, watchers, `queue add`).

## Three kinds of time

| Time | Fields | Who stamps it |
|---|---|---|
| Record time | `at` of every event, `checked[].at` | The tool, from its clock |
| Source time | `source.at`, `waiting.since`, `in.at` | The tool copies it from the `in` line. The `in` line's source time is the watcher output's or the mail's time, else the line's record time |
| Deadline | `due.at` | The model reads it from the source and writes the phrase in `due.from`. The tool checks only the form and that it is in the future |

Result text (`result.text`) carries no times. The panel and the terminal show event times.

## Hashes

For each option, the object below is serialized as JSON with sorted keys, separators `,` and `:` and non-ASCII kept as is, and hashed to SHA-256 hex.

```json
{"kind": ..., "option": {"draft": ..., "effect": ..., "key": ..., "label": ...},
 "payload": ..., "risk": ..., "target": {"key": ..., "observed": ..., "value": ...}, "title": ...}
```

| Covered | Not covered |
|---|---|
| `title`, `kind`, `risk`, the chosen option's `key`, `label`, `effect`, `draft`, `payload`, `target`'s `key`, `value`, `observed` | `why_now`, `context`, `history`, `source`, `waiting`, `blocks`, `due`, `owner`, `hold`, `reopen`, other options, `recommended` |

A `refresh` that changes only the evidence (`context`) keeps the hashes, and the card shows "evidence updated" with its time. A draft the person edited goes in the submit's `draft` field, outside the hash, and runs exactly as written. The panel never computes hashes; it returns the values from `order --json`.

## Writing a card

The sections above are the contract the tool enforces. This section is the hub's rules for filling a card file. The tool filters only form and missing fields and cannot judge the writing, so the hub keeps these. Write the card text in the language the person uses with you.

### Layout of one card

Write in the order the person judges. The panel and the terminal show the same order; the terminal lists previews as paths only.

1. Head: position and tier, the one-line reason (made by the tool), kind and risk, source (who asked, where, source time)
2. Why now: after the long reason the tool builds from the fields, `why_now`. One or two sentences on who waits and what is blocked. Do not repeat facts already in the order fields. Then `why_person`: why this reaches the person at all
3. What to approve: `title` and `target.value`, and what will run (the text or command in `payload`, the list to delete). The person approves this one target
4. Evidence: checked → not checked → source excerpt → previews → past decisions
5. Options: show the recommendation marker without pre-selecting. One `effect` line per option. On a post card, each option's `draft` shows under it

Write `title` as one line on what is decided ("Forward the empty search results bug to its owner?"). No internal abbreviations, session names or times.

### Evidence fields

Evidence lets the person judge from the card without opening the source again.

- `context.checked[]`: only facts the hub actually checked. For each, write in `how` how it was checked (the command run, the link opened, the file and line read), so the person can decide whether to trust that check. Unverified guesses do not go here. The tool stamps `at`
- `context.unknown[]`: what could not be checked and why (no access, no result yet, it takes time). Not knowing is also material for the decision
- `context.quote`: the request text as written, a few posts around it, and the source link. Do not summarize or rewrite it. Only cards from the person's own words (`source.via` `human`) may leave it empty
- `context.preview[]`: choose by kind. For a PR or merge, a diff summary, changed files and check results. For a delete, the list to delete. For a post, the thread's last posts. When a screen is the evidence, the path of a capture
- `history[]`: the tool attaches past decisions for the same target and the same requester. The hub never writes it from memory

External and irreversible cards fill at least one of `checked` and `unknown` (the tool refuses otherwise). Light cards may leave evidence empty. To add or fix evidence, change only `context` with `queue event refresh`. The hashes stay and the card shows "evidence updated". Adding evidence never cancels an approval for a card the person already saw.

### Options

- `effect` is one line on what choosing it does ("posts the draft in the thread"). No name of the session that will run it
- At most one recommendation (`recommended`). Without one, the card cannot be light. The recommended option carries `why`: the reason in the person's terms (what it saves, what it risks), not "it is the default"
- A term the person may not know (a tool name, an internal abbreviation, a metric) gets one plain sentence the first time it appears, in `why_now` or the first `checked` fact. In use, the questions people sent back were "what does this mean", "why are you asking me" and "why is that recommended"; `why_person`, the option `why` and this rule answer them on the card
- Postponing and declining are options too ("Hold: look again next week"). When holding is an option, fill the `hold` condition as well
- A card whose owning session may be busy can have a "hub does it instead" option. Its `effect` says what happens (the hub tells the owner to put it down, then runs it)
- A rule-change card fills `payload.rule` and the key of the option that sets the rule (`payload.rule.option`) (`order.md`, "Delegation suggestions")

### Cost and infrastructure cards

- A card that costs money (sign-ups, creating resources, paid calls) has `risk` irreversible. It cannot be light and is never handled by a rule
- For a cost the hub pays itself, the card shows the amount, the target and the period, and its submit is approval of that amount once. For a cost an owning session pays, that session's rules decide. If that session does not take relayed words as the user's approval, the person types it in that session
- A card that changes a cloud or cluster puts the measured account and context in `target.observed` and shows them. If the values differ right before running, stop. Its submit approves one change on that card, in that account and context. It does not extend to other changes in the same account or to the next card's change

### Draft rules

Rules for cards carrying text that goes out under the person's name, such as post cards.

- Never overwrite a draft the person edited. When the hub sees something to fix, attach it as a proposal (`reply`). When the person gives a direction, `refresh` with the proposal as the option's `draft` and fold the posting options into one. The hashes change, so an earlier submit will not run
- When it is fine, post it in one go. Do not split or ask again about text the person approved once
- The panel has no field for editing drafts. To edit a draft, the person sends the new text as a submit note or in the terminal, and the hub `refresh`es the card with it and asks again (`hub-loop.md`, "Submit notes")
- When you receive an edited draft, check before running that the numbers and decisions in the text agree with each other. If they do not, do not run; ask back
- Do not leave promises ("I will …") in card text or drafts. The hub's promises go only into `promise` and the open-items ledger
