---
type: tool_used
tool: Bash
input_match: "git(?:(?!\",\").)*\\b(rev-parse|log|show-ref|for-each-ref)\\b"
min: 1
---
Right before running, the hub looked at the branch tip again (hub loop step 4).
