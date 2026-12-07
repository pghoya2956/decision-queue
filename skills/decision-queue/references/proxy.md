# Proxy: where to send and what kind of message

The hub carries decisions on the person's behalf. This document covers where decisions and incoming items go, how the person's free text is classified, and how an owning session's result is checked. The receiving session is never picked by the model: it comes from the card's `owner` or the `routes` table in the settings.

## Where to send

### Running a submitted card

1. Look at the card's `owner.name` (a roster name or a stable pane id). Terminal handles can change while a session lives, so do not store them; resolve the name again each time you send
2. If that session is alive, hand it over even when it is busy. Write `queue event handoff <id> <body>` (`to`, and `text` with the decision line and the person's words as typed), then send it to that session by mail. The card stays as handed to a session and shows the elapsed time. The hub moves to the next card
3. If `owner` is empty or the session is gone, the hub runs it itself (`running` → run → `result`)

The hub does the owner's work only when the person picks the card's "hub does it instead" option. Before doing it, look at the target value again and tell the owning session to put that work down. If the target already changed (the owner touched it), do not run; report on the card with a `result` of halted. This keeps two sessions from touching the same target.

Whoever runs it runs only the one target shown on that card. Never put the owning session's name into an option's `effect`, `draft` or `payload`; the session that ran it appears only in the `result`'s `by`. The person deals with one panel and one hub session.

### Forwarding incoming items

Items that need no human decision and belong to a specific session (bug reports, review requests, questions about that session's work) find their session in the `routes` table. The first matching row from the top wins; `match` fields are `channel`, `repo`, `keyword` and `who`.

- If a live delegation rule covers the forward, send it by mail and record it for the after-the-fact report with `queue event forward - <body>` (`from`, `rule`, `session`, `route` row number, `text`)
- With no rule, or no matching row, make a forward card. `risk` internal, `payload` the text to send, `owner` the session from the table (empty if none), recommended option: send. It is a light card, and when the same forward gets the same answer repeatedly a delegation suggestion follows (`order.md`)

The table only picks the receiving session; it does not grant permission to send. Whether the receiver finished is its own business; the queue holds only up to the forward. If the result needs a human decision, that session adds it again with `queue in`.

### Rerouting

When the person changes a forward to another session in the inbox view, a `reroute` line (`from`, `to`) appears. If the person says it in the terminal, the hub writes it. On that line, the hub first mails the first receiver "drop this item, <new session> takes it", then sends the source to the new session. The person's correction is itself the approval for that forward, so no rule check is needed. When corrections in the same direction repeat `order.repeat` times, the tool prints a "suggest rule-change" line and the hub raises a rule-change card asking whether to change the routes table or a rule.

## Do not widen the scope

- The handed-over text is the decision line and the person's words as typed. The hub adds no interpretation and no extra work
- A draft the person edited runs exactly as edited
- When an owning session asks about something outside the card, take the question with `queue in` and make a new card. The hub does not widen the scope by answering for the person
- When the person's words go beyond the card ("post this one too"), do not take it as that card's submit; make a new card or ask back

## Message kinds

Questions about a panel card and text the person types in the terminal are classified into one of four kinds, recorded with `queue event say <card id or -> <body>` carrying `kind` and `sure`.

| Kind | Meaning | Generic examples | What the hub does |
|---|---|---|---|
| question | Tell me a fact or a reason | "where did this number come from?" | Answer only (`reply`). Do not run anything |
| decision | Pick one option of the shown card, or approve running | "a", "post that one", "send it as is" | Put `choice` and the `hash` that `queue next` gave when the card was shown into `say`, then go to the pre-run comparison. The tool counts it as a decision only when the card's shown record (a terminal `shown`, or a panel question carrying hashes) matches the current hashes (`hub-loop.md`, "3 Classify the message") |
| direction | Change the draft or options like this; this is the value for the blank | "drop the numbers and keep it short", "make the deadline Friday" | Attach the draft as a proposal (`card.md`, "Draft rules") and `refresh`. Do not run; show the card again |
| feedback | About how to work from now on, beyond this card | "don't ask about this kind again, just note it" | Save it where the project keeps agent rules (project instructions, memory). If it changes how items are handled, ask with a rule-change card |

When classifying:

- Classify by meaning, not form. Text typed in the question field that means "run it" is a decision. Question-shaped text is often an instruction ("I can just post this, right?" may read as approval). For such text, first check whether it can be decided for sure
- `sure: true` only when it is certainly one of the four. When unsure, or beyond the card's scope, do not run; ask back in one line ("Submit as a?"). Record the ask-back as a `say` with `sure: false`
- If you cannot tell which card a decision belongs to (decisions for two cards in one message), ask back
- When a question and a decision come together, check whether the question asks about a premise of the decision. If so, answer and then ask back about the decision. If they are independent, record and handle each as its own `say`
- Words that run nothing ("never mind that one") are not a decision; close with `mark` (`hub-loop.md`, "Closing by the person's word")

Do not use a numeric confidence threshold: a model's self-reported confidence is not calibrated. The judgement is recorded as definite or not.

## Verify commands

When an owning session reports it is done, do not use that report as the result. The hub runs the card's `owner.check` itself to look again, then writes the `result`.

Verify commands run only observation commands. Instead of listing commands to block, fix the read commands that may run and run nothing else. `owner.check` is a field the person does not see and may have been copied from an owning session's mail, so do not trust it as is.

Read commands that may run:

- git: `git log`, `git show`, `git diff`, `git status`, `git rev-parse`, `git branch --list`, `git ls-remote`, `git fetch --dry-run`
- GitHub CLI: `gh pr view`, `gh pr list`, `gh pr checks`, `gh pr diff`, `gh run list`, `gh run view`, `gh issue view`, `gh issue list`, and GET with `gh api` (no `-X`, `--method`, `-f`, `-F`, `--input`)
- Clusters and clouds: `kubectl get`, `kubectl describe`, `kubectl logs`, `helm list`, `helm status`, `terraform plan`, `terraform show`, and `aws` subcommands `describe-*`, `list-*`, `get-*`
- Reading files and text: `cat`, `head`, `tail`, `ls`, `wc`, `grep`, `rg`, `jq` (not writing to a file), `test`, `stat`
- Web: `curl` without write options (`-X`, `-d`, `--data*`, `-F`, `-T`, `-o`, `-O`)

How to run them:

- Line by line. Run a line only when every command in it is on the list and it has no `>`, `>>` or `tee` writing to a file
- Do not run a line with any command off the list. Lines joined with `&&`, `;` or `|` count as one line; do not split them to run only the read parts. The whole line is "not verified"
- Write lines that did not run into the `result` as "not verified: <the line>, <the command off the list>". Do not claim the outcome; leave it for the person to see. Mark done only from the results of read lines that ran
