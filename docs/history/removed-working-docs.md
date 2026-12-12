# Removed working documents

Planning notes, progress logs and review reports that described the code at one point in time
were removed in v1.16.0 (T-06.5-04; audit findings ARCH-09, QUAL-14). They contradicted the
current code (open bugs that were fixed, an authentication policy that no longer applies, an
MQTT progress source the code does not use), were partly in German, and one held a maintainer's
host notes. The current documentation is `AGENTS.md`, `docs/agents/` and `README.md`.

Their last version is in the history: `git show c9bbe19:<path>`.

| Path | What it was |
|---|---|
| `CODE_REVIEW_REPORT.md` | Code review of June 2026 (German); its open items were fixed since |
| `PROGRESS.md` | Progress log of February 2026 |
| `IMPLEMENTATION_PLAN.md` | Feature roadmap (console, history, temperature chart, timelapse, Home Assistant), completed |
| `documentation/PROGRESS.md` | Docker deployment notes of an upstream maintainer (German) |
| `documentation/APPRISE_INTEGRATION_PLAN.md`, `APPRISE_PROGRESS.md`, `APPRISE_TASKS.md` | Apprise integration plan and task list, implemented |
| `documentation/SECURITY_AUDIT.md`, `SECURITY_IMPLEMENTATION_PLAN.md` | Security audit and plan (German), superseded by the v1.12.0 security fixes |
| `ankerctl-plugin/` | Claude Code plugin (German) duplicating `AGENTS.md`, out of date |
