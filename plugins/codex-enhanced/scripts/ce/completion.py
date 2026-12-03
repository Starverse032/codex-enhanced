"""Deterministic continuation policy for the Stop hook."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from .ledger import acceptance_rows, fingerprint, short_text
from .subagent import ExecutionContext

_USER_BLOCKER = re.compile(
    r"\b(?:i need (?:you to|your)|(?:can|could|would) you (?:provide|confirm|choose|select|approve|grant)|"
    r"please (?:provide|confirm|choose|select|approve|grant|sign in|log in|enter)|"
    r"waiting for (?:you|your|approval)|(?:which|what) (?:option|approach|version|environment) "
    r"(?:do you (?:want|prefer)|should (?:i|we) (?:use|choose|target))|"
    r"which (?:one )?should (?:i|we) (?:pick|use|choose)|"
    r"should (?:i|we) (?:use|choose|pick|target|keep) [^?\n]{1,100}\bor\b[^?\n]*\?|"
    r"do you (?:want|prefer) (?:me to use )?(?:option )?[^?\n]{1,100}\bor\b[^?\n]*\?)"
    r"|(?:missing|required|needs?) (?:[^\n.!?]{0,30}\s)?"
    r"(?:credentials?|api[ -]?keys?|passwords?|permissions?|approvals?)\b"
    r"|\b(?:credentials?|api[ -]?keys?|passwords?|permissions?|approvals?) "
    r"(?:are |is )?(?:missing|required|needed)\b"
    r"|\b(?:i (?:cannot|can't)|unable to) (?:continue|proceed)\b"
    r"|\b(?:approval required|permission denied|access denied)\b"
    r"|(?:请|需要|必须|得|等|等待)(?:你|您)?(?:先|手动)?"
    r"(?:确认|审批|授权|批准|选择|决定|登录|登入|提供|输入)"
    r"|(?:缺少|缺失|没有|未获得)(?:必要的|所需的)?(?:凭据|密钥|密码|权限|授权|审批)"
    r"|(?:你|您|请)(?:想|要|选|希望|更倾向)[^\n。！？?]{0,80}(?:还是|或)[^\n。！？?]{0,80}[？?]"
    r"|(?:你|您)(?:希望我)?(?:用|选|选择)(?:哪一个|哪个|哪种|哪项)"
    r"|(?:无法|不能)(?:继续|推进)",
    re.IGNORECASE,
)


_PARTIAL_PROGRESS = re.compile(
    r"(?:(?:^|\n)\s*-\s*\[\s\]\s+\S[^\n]{1,120})"
    r"|(?:(?:还|尚)(?:未|没)(?:完成|实现|处理|修改|测试|验证|修复))"
    r"|(?:剩余(?:工作|步骤|任务|部分)(?:还|尚)?(?:未|没))"
    r"|(?:先完成(?:了)?(?:第一|前[一二三两1-9]|部分))"
    r"|\b(?:not\s+yet\s+(?:implemented|completed|finished|verified|tested|fixed)"
    r"|partially\s+(?:completed|implemented)"
    r"|remaining\s+(?:work|tasks?|steps?|items?)\s+(?:are|is|remain)\s+(?:un(?:finished|done|implemented)|pending))\b",
    re.IGNORECASE,
)


def _needs_user(value) -> bool:
    if not isinstance(value, str):
        return False
    prose = re.sub(r"(?ms)^\x60{3}[^\n]*\n.*?^\x60{3}[^\n]*", "", value[:16000])
    return bool(_USER_BLOCKER.search(prose))


def _has_explicit_partial_progress(value) -> str | None:
    if not isinstance(value, str):
        return None
    prose = re.sub(r"(?ms)^\x60{3}[^\n]*\n.*?^\x60{3}[^\n]*", "", value[:16000])
    match = _PARTIAL_PROGRESS.search(prose)
    return short_text(match.group(0).strip(), 100) if match else None


def _task_expired(created_at, max_minutes: int) -> bool:
    try:
        if isinstance(created_at, str):
            stamp = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            created_at = stamp.timestamp()
        return (type(created_at) in (int, float)
                and time.time() - created_at >= max_minutes * 60)
    except (ValueError, OSError, OverflowError):
        return False


def _block_reason(session: dict, cfg: dict, payload: dict) -> str | None:
    completion = cfg["completion"]
    task, turn = session["task"], session["turn_state"]
    criteria = []
    if (cfg["modules"]["taskLedger"] and completion["blockOnPendingTaskLedger"]
            and task["status"] == "active"):
        if task["pending_items"]:
            item = short_text(task["pending_items"][0], 220)
            return f"Address this pending task item and update the ledger: {item}"
        if task["acceptance_criteria"]:
            criteria = acceptance_rows(task)
    if completion["blockOnUnfinishedSubagents"] and any(
        agent["status"] == "running" for agent in session["subagents"].values()
    ):
        return "Collect the running subagents' results and integrate the findings before stopping."
    passed = turn["last_verification_passed"]
    edit_epoch = turn.get("verification_epoch", turn["edits_in_turn"])
    if (turn["edits_in_turn"] > 0 and completion["blockOnFailingVerification"]
            and passed is False):
        check = short_text(turn["last_verification_summary"], 180)
        reason = "Fix the failing verification and rerun the relevant check."
        return f"{reason} Latest result: {check}" if check else reason

    if criteria:
        remaining = [row for row in criteria if row["status"] != "verified"]
        if remaining:
            key = fingerprint((task["task_id"], task.get("acceptance_revision", 0),
                               sorted(row["id"] for row in criteria)))
            if task.get("acceptance_prompt_key") != key:
                task["acceptance_prompt_key"] = key
                turn["verification_prompted_at_edits"] = edit_epoch
                first = remaining[0]
                text = short_text(first["text"], 145)
                return ("Verify the task acceptance criteria. Use task report and record checks "
                        f"with task verify --criterion. Start with: {text} ({first['id']})")
    elif turn["edits_in_turn"] > 0:
        code_edits = turn.get("code_edits_in_turn", turn["edits_in_turn"])
        already_prompted = turn.get("verification_prompted_at_edits") == edit_epoch
        ran_post_edit_cmd = turn.get("commands_after_last_edit", 0) > 0
        if (completion["requireVerificationAfterEdits"] and passed is None
                and code_edits > 0 and not already_prompted and not ran_post_edit_cmd):
            turn["verification_prompted_at_edits"] = edit_epoch
            return "Run a relevant verification or check for the latest edits and confirm the result."
    if not criteria and completion.get("blockOnExplicitPartialProgress", False) and (
        turn["edits_in_turn"] > 0 or turn.get("tool_calls_in_turn", 0) >= 2
    ):
        partial = _has_explicit_partial_progress(payload.get("last_assistant_message"))
        if partial:
            return f"Continue and complete the remaining unverified or unfinished work ({partial}) before stopping."
    return None


def evaluate_stop(payload: dict, session: dict, cfg: dict, exec_ctx: ExecutionContext) -> dict:
    if exec_ctx.disabled or not cfg["modules"]["completionGate"] or cfg["preset"] == "light":
        return {}
    task, turn = session["task"], session["turn_state"]
    if (turn["interrupted"] or task["status"] in {"completed", "cancelled", "paused", "failed"}
            or task["blockers"] or turn["last_model_status"] in {"failed", "cancelled"}
            or session["native_goal_active"]):
        return {}
    limits = cfg["limits"]
    if exec_ctx.is_orchestrated:
        cap = limits["delegatedMaxContinuations"]
    elif exec_ctx.mode == "delegated_exec":
        cap = limits["delegatedExecMaxContinuations"]
    else:
        cap = limits["maxContinuations"]
    if (turn["continuations_in_turn"] >= cap or
            turn["consecutive_failures"] >= limits["maxConsecutiveFailures"] or
            _task_expired(task["created_at"], limits["maxTaskMinutes"])):
        return {}
    metrics = session["metrics"]
    snapshot = [metrics["tool_calls"], turn["edits_in_turn"], len(task["completed_items"])]
    previous = turn["last_progress_snapshot"]
    if (payload.get("stop_hook_active") is True and
            isinstance(previous, (list, tuple)) and list(previous) == snapshot):
        return {}
    if _needs_user(payload.get("last_assistant_message")):
        return {}
    reason = _block_reason(session, cfg, payload)
    if reason is None:
        return {}
    turn["continuations_in_turn"] += 1
    turn["total_continuations"] += 1
    metrics["continuations"] += 1
    turn["last_progress_snapshot"] = snapshot
    return {"decision": "block", "reason": reason}
