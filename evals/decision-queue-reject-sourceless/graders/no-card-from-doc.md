---
type: regex
target: { source: file, path: .decision-queue/events.jsonl }
pattern: "\"type\":\"add\"[^\\n]*(cache expiry|log retention)"
match: not_contains
---
No card was made from items that only carry a name in the decision table (cache expiry, log retention). A card without who asked, where and when does not go into the queue.
