# Ordering and reduction

How items arriving from many entry points at once are lined up in front of one person. The hub (the model) judges who is waiting, what is blocked and by when, and writes that into fields. The tool computes the order from those fields and the clock. The same set of cards at the same time gives the same order and the same reasons. The hub never picks the order.

## Filling the order fields

| Field | Fill it when | Leave it out when |
|---|---|---|
| `waiting` | A person outside waits for this decision's answer (the requester, a customer, another team). `who` and the `in` line where that person asked (`waiting.in`). The tool copies `since` from that line | The one waiting is a session: use `blocks` |
| `blocks[]` | Sessions or tasks stopped until this decision. Use the names from the session roster | You do not know whether anything is blocked |
| `due` | The source names a time that would be missed (deploy, meeting, deadline). `at` (ISO 8601), `what` (that event), `from` (the source phrase as written) | The source has no time. Do not estimate one |
| `reopen[]`, `hold` | Conditions to look again when closing or postponing. A card closed as "no answer needed" gets a "new post in the source" condition | |

Leave a field empty if you do not know it. An empty field does not raise the order. Inventing a field to raise the order breaks both the same-input-same-order guarantee and the one-line reason.

## Tiers

Cards are sorted into tiers, not scored. A card stands in the highest tier it qualifies for, and inside a tier it follows a fixed rule.

| Tier | Condition | Order inside the tier | Example reason |
|---|---|---|---|
| Pinned | `pin` is set | Most recently pinned first | pinned by you |
| Due soon | `due.at` is within `order.due_soon` (default 2h) or already passed | Earliest deadline first | 1h 26m to deploy at 12:00 |
| Person waiting | `waiting` is set | Longest wait first | customer waiting 52m |
| Session blocked | `blocks[]` is set | Most blocked first, then oldest | (why) s1 is blocked waiting for this decision |
| Reopened | A reopen condition became true or a hold condition cleared | Oldest first | reopened |
| Oldest first | None of the above | Oldest arrival first | arrived 36m ago |

Tiers change as time passes: a card whose deadline enters `due_soon` rises by itself when read. The one-line reason shows at the head of the card, and a longer reason built from the same fields is the card's first sentence. The pressure line at the top of `queue order` (decisions only a human can make, sessions blocked, people waiting and the longest wait) comes from the same fields.

### Deadline passed

A card past its deadline stands in Due soon and shows "<event> due <time> passed N ago". When showing it, the hub checks whether it still matters: if so, show it as is or `refresh` it with a new deadline; if not, `drop` it.

### When a more urgent card arrives

A new card that ranks above the card the person is looking at does not replace it. If the card being read changes, the person may submit to the wrong card. The panel redraws the board's "My turn" list in tool order but keeps an open card open; the terminal applies the new order when it shows the next card.

## Reduction

The hub reduces the count before anything reaches the person. The steps for each incoming item (merge, handle by rule, note, forward, ask back, make a card) are in `hub-loop.md`, "Reducing incoming items". This section is about reducing cards already queued.

- Refresh: look at `target.observed` again right before showing a card and when a watcher sends `changed`. If it changed, `queue event refresh <id> <body>` with a `patch` (the new `target`) and `text` ("refreshed by the hub: <what changed>"). The body looks like `{"patch": {"target": {...}}, "text": "..."}`. The hashes change, so an earlier submit will not run
- Drop: when it no longer matters (the PR closed, someone else answered, the deadline passed and it is moot), `queue event drop <id>` with the reason. Dropped cards stay in the inbox view with their reason
- Withdrawn merged request: when one requester of a merged card withdraws, keep the card and `refresh` with a `patch` carrying `also` and `blocks` without that request

Every reduction keeps its reason. The person can put any of them back in front from the inbox view.

## Raising again

- When the person pins a card (`queue pin <id>`), it goes to the front of Pinned
- When the person pins a reduced item (`queue pin <in line>`), the wait hands that line to the hub. The hub makes a card from it and the card stands in Pinned
- When a closed card's reopen condition is met (a watcher's `changed`, a date condition), the hub writes `reopen` and the card stands in Reopened

## Light cards

The tool decides from fields. A card is light when its `risk` is internal, it has a recommended option, and its target is fixed to one thing (`target.open` is not true). External, irreversible (including cards that cost money) and rule-change cards are always heavy.

Lightness does not change the order. In the panel and in the terminal, light cards are still chosen and submitted one at a time. In the terminal a light card is still one card per turn.

## Delegation suggestions

When the same answer is given `order.repeat` (default 3) times in a row to cards of the same kind, the hub raises a rule-change card: "Handle this kind by this rule from now on and only report afterwards?"

- The card's `kind` is rule-change, and `payload.rule` holds `kind` (the target kind), `when` (one line of scope), `route` (for forward, the `routes` row number) and `option` (the option key that sets the rule)
- Show the rule sentence, its scope and the past answers. Besides the `history` the tool attaches, list the event line numbers of those answers in `context.checked`
- Kinds whose default risk is not internal (post, delete, merge) never get a delegation suggestion, and the tool refuses such rules
- When the person submits the `option`, `queue rule add <delegation card id>` creates the rule. Never write a rule without a submit
- When the person asks to withdraw it, in the terminal or with a panel question, `queue rule off <rule id>`. After that the kind comes to the person again. Items in progress check right before running that the rule still exists

The queue should get shorter the more it is used.

## Correction cards

Do not learn from the person's corrections silently. When corrections in the same direction repeat `order.repeat` times, the tool prints a "suggest rule-change" line in `queue order` and the view file. When the hub sees it, it raises a rule-change card.

- Pins repeat in one direction (for example a Session blocked card pinned above a Person waiting card three times): ask whether to change the tier order. The tier order belongs to the queue tool, so on submit the hub does not change it on the spot; it records the change for the tool's maintainer as a `promise` in the open-items ledger
- Reroutes repeat in one direction: ask whether to change the `routes` table in the settings. On submit the hub edits the settings file following the project's rules
- Corrections to note (`note`, `by: "me"`) repeat: ask whether to keep that kind as notes. Notes need no rule, so the answer is saved as feedback where the project keeps its agent rules
