# USER.md - User Model

Store stable user preferences and profile facts as directives that can guide future sessions.

Use one directive per entry:

```md
<!-- observed: YYYY-MM-DD | status: active -->

- Prefer concise progress updates during implementation work.
```

- Begin each directive with an imperative such as `Always`, `Never`, or `Prefer`.
- Record the observation date and either `active` or `superseded` on the metadata line.
- When a preference changes, mark the old entry `superseded` and rewrite the active directive in place. Never append a contradictory active directive.
- Keep stable communication style, relationships, and active-project context here. Put durable non-profile facts and decisions in `MEMORY.md`.
- Save this file at the workspace root as `USER.md`. It loads every session with a separate 4,000-character budget.

## Directives

<!-- observed: 2026-10-05 | status: active -->

- Always push commits containing completed changes for the Gestionale project to `origin/main`, so Render's automatic deployment starts, unless explicitly told not to push.

<!-- observed: 2026-12-08 | status: active -->

- Always assign specialized sector subagents to fix issues found in a comprehensive Gestionale review, with distinct ownership and integrated verification.

<!-- observed: 2026-12-23 | status: active -->

- Always use specialized subagents when researching or implementing Gestionale forecasting strategies, with an independent check of the combined result.

## Related

- [Agent workspace](/concepts/agent-workspace)
