# Running Gentree in Claude Code

## One-time setup
1. Unzip this kit into a new empty folder, e.g. `~/dev/gentree`, and `cd` into it.
2. Export the plan document as Markdown and save it to `docs/PLAN.md` (optional but recommended).
3. `git init && git add -A && git commit -m "Add agent kit"`
4. Create a venv and install tools so the agents can run gates:
   `python3.11 -m venv .venv && source .venv/bin/activate`
   `pip install "PySide6>=6.6" "pymongo>=4.6" pytest pytest-qt ruff mypy`
5. Start Claude Code in the folder: `claude`
   (Run `/agents` to confirm `builder` and `tester` are listed.)

## Run
- One milestone at a time (recommended; review the diff and commit between milestones):
  `/milestone M0`, then `/milestone M1`, ... through `/milestone M10`
- Or hands-off for the headless core:
  "Run /milestone for M0, M1, M2, M3 in order, stopping on any failure."

## Manual prompts (if you prefer not to use the command)
Builder: "Use the builder subagent to implement milestone M<n> per CLAUDE.md."
Tester:  "Use the tester subagent to verify milestone M<n> per CLAUDE.md."
