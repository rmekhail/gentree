---
description: Build and verify one Gentree milestone (builder, then tester, loop on failure)
argument-hint: M0..M10
---
Run milestone **$ARGUMENTS** end to end. You are the orchestrator; do not write code yourself.

1. Confirm `$ARGUMENTS` is M0 to M10 and that every earlier milestone has a commit `M<n>: ...` in `git log`. If not, stop and report.
2. Invoke the **builder** subagent with: "Implement milestone $ARGUMENTS per CLAUDE.md."
3. Invoke the **tester** subagent with: "Verify milestone $ARGUMENTS per CLAUDE.md."
4. If the tester's VERDICT is FAIL, invoke **builder** again with the tester's full report and "Fix these defects and add regression tests", then re-run **tester**. Repeat up to 3 loops.
5. On PASS, confirm `git status` is clean and show the final tester report and the milestone commit hashes. On 3 consecutive FAILs, stop and give the user the latest report; do not continue to the next milestone.
