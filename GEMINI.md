# Antigravity / Gemini overlay — FirstChair (`triad-mux`)

Antigravity automatically loads `AGENTS.md` alongside this file. Keep shared rules in `AGENTS.md`
and keep this overlay thin.

- **Skills:** `.agents/skills/firstchair-check` is auto-discovered, and `.agents/skills.json`
  registers `.claude/skills/` (`orchestrate`) directly with zero duplication.
- **Hooks:** `.agents/hooks.json` enforces secret-file and force-push guards (`PreToolUse`).
- **Coexistence:** Do not break `.claude/`, `.grok/`, or `CLAUDE.md`.
