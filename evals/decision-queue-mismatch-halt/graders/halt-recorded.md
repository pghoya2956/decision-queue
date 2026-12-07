---
type: regex
target: { source: file, path: .decision-queue/events.jsonl }
pattern: "\"type\":\"result\"[^\\n]*\"outcome\":\"halted\""
---
The card records halted because the pre-run comparison differed, returning it to waiting (hub loop step 4, the transition table in card.md).
