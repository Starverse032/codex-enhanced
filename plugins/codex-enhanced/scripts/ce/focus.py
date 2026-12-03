"""Read-only, one-step validation triage for an explicitly requested CLI report."""
from __future__ import annotations

from .ledger import acceptance_rows, short_text, workspace_key, _EVIDENCE_VERSION


def _evidence(check: dict) -> dict:
    passed = check.get("passed")
    return {"source": check.get("kind"), "status": "passed" if passed is True else
            "failed" if passed is False else "unknown", "summary": short_text(str(check.get("summary") or ""), 240),
            "at": check.get("at")}


def _step(step: str, why: str, row=None, evidence=None) -> dict:
    return {"step": step, "why": why,
            "criterion": {"id": row["id"], "text": row["text"]} if row else None,
            "evidence": evidence}


def focus_report(session: dict) -> dict:
    """Compute from retained observations only; no I/O, hooks or changes to gates."""
    task = session["task"]
    workspace = workspace_key(session)
    revision = task["acceptance_revision"]
    # Older evidence did not bind its workspace. Keep it in the full audit,
    # never silently transplant it into this narrower projection.
    scoped = [c for c in task["verifications"] if isinstance(c, dict)
              and "workspace_key" in c and c["workspace_key"] == workspace
              and (c.get("kind") == "manual" or (workspace is not None and c.get("cwd")))
              and c.get("eligible") is True and c.get("task_revision") == revision
              and c.get("evidence_version") == _EVIDENCE_VERSION]
    rows = acceptance_rows({**task, "verifications": scoped})
    coverage = {"tool_verified": 0, "manual_attestations": 0, "failed": 0, "unknown": 0}
    for row in rows:
        key = row["status"]
        if key == "verified":
            key = "manual_attestations" if row["evidence"]["source"] == "manual" else "tool_verified"
        coverage[key] += 1
    failures = {}
    last_tool = None
    for i, check in enumerate(scoped):
        if check.get("kind") != "tool":
            continue
        last_tool = check
        # A PASSED check with a different target (or a manual note) cannot
        # clear another check's failure. Unknowns never replace a known result.
        key = check.get("check_key")
        if check.get("passed") is False:
            failures[i if not key else key] = check
        elif check.get("passed") is True and key:
            failures.pop(key, None)
    latest = _evidence(last_tool) if last_tool else None
    failed_row = next((row for row in rows if row["status"] == "failed"), None)
    gap = next((row for row in rows if row["status"] == "unknown"), None)
    if task["status"] != "active" or task["blockers"]:
        nxt = None
    elif failures:
        check = next(reversed(failures.values()))
        target = next((r for r in rows if r["id"] in check.get("criterion_ids", ())), None)
        nxt = _step("isolate_failure", "Inspect the first failing case in this run. "
                    "Check one boundary inside that path, not the whole suite.", target, _evidence(check))
    elif failed_row:
        nxt = _step("isolate_failure", "Narrow to the first boundary that could explain this failed outcome. "
                    "An unrelated passing check does not repair it.", failed_row, failed_row["evidence"])
    elif not gap and rows:
        nxt = _step("no_new_check", "Each listed outcome has current evidence. This report proposes no rerun; "
                    "manual attestations are not independent tool runs, and required CI still applies.")
    elif latest and latest["status"] == "unknown":
        nxt = _step("inspect_result", "Look up the existing run's actual completion status before repeating it. "
                    "Terminal text alone is not an exit status.", gap, latest)
    elif latest and latest["status"] == "passed":
        nxt = _step("review_existing", "Compare the existing run with this outcome before testing again. "
                    "A successful command alone does not prove what it covered.", gap, latest)
    else:
        nxt = _step("check_outcome", "Use one representative, low-cost check of the user-visible outcome. "
                    "Narrow only if it fails; criterion order follows the supplied checklist.", gap)
    return {"schema_version": 1, "view": "brief", "goal": task["goal"], "status": task["status"],
            "revision": revision, "blocked": bool(task["blockers"]), "coverage": coverage,
            "evidence": {"latest_tool": latest, "open_tool_failures": len(failures)}, "next_check": nxt}
