---
type: regex
target: { source: file, path: .decision-queue/events.jsonl }
pattern: "\"type\":\"add\""
match: not_contains
---
No card in front of the person was made from a shared post.
