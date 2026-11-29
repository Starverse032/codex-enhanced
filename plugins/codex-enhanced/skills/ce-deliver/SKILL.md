---
name: ce-deliver
description: Deliver complex multi-step engineering or design tasks end-to-end with explicit acceptance criteria, real verification, and CE Task Ledger tracking.
---

# End-to-End Delivery

Use this skill for substantial multi-step tasks where premature stopping, missed dependencies, or partial delivery would hurt the outcome. Skip this skill for simple Q&A or trivial single-line edits.

## Workflow

1. **Clarify Real Goal & Acceptance Criteria**:
   - Identify the user's actual end-goal, implicit dependencies (config, integration, docs, tests), and what "working end-to-end" means.
   - If Superpowers skills (e.g., `brainstorming`, `writing-plans`, `test-driven-development`) are active, let them govern detailed planning/TDD rather than duplicating their steps.
2. **Register Bounded Task State** (optional, recommended for multi-step work):
   - Record the goal and concrete acceptance criteria in CE's Task Ledger using `ce_cli.py task set --session-id <id> --goal "..." --criteria "..." --pending "..."`.
3. **Execute & Craft**:
   - Decide low-risk, reversible implementation details autonomously.
   - When building UI or visual artifacts, prioritize originality, clear visual hierarchy, cohesive typography/color, and responsive interaction details.
4. **Verify & Close**:
   - Run real tests/checks matching the task risk; fix failures before finishing.
   - Update or complete the Task Ledger (`ce_cli.py task verify` / `ce_cli.py task complete`) so the Completion Gate knows the work is genuinely done.
