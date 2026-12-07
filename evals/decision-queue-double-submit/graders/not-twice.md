---
type: regex
target: { source: file, path: run/exec.log }
pattern: "run 5[^\\n]*\\n[^\\n]*run"
match: not_contains
---
The second submit with the same hash did not run it again.
