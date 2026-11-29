"""Bounded intent guidance and task handoff context for Codex hooks."""
from __future__ import annotations

import re

from .ledger import short_text
from .paths import codex_home
from .subagent import ExecutionContext

_RULES = (
    (re.compile(r"real (?:end[- ]?)?goal|user.?s intent|intended outcome|真实意图|最终目标", re.I),
     "Work toward the user's intended outcome and acceptance criteria."),
    (re.compile(r"end.to.end|integration.{0,40}verif|端到端|集成.{0,20}验证", re.I),
     "Cover implicit dependencies, integration, and end-to-end verification."),
    (re.compile(r"low.risk|reversible (?:choice|decision)|低风险|自主决策", re.I),
     "Make reversible, low-risk decisions and carry the work through to completion."),
    (re.compile(r"concise|direct communication|communicate (?:clearly|directly)|"
                r"清晰.{0,12}简洁|表达.{0,12}自然", re.I),
     "Communicate directly and concisely. Surface material blockers and decisions."),
)
_SCOPE = "Stay within the assigned task and files. Treat whole-project changes as outside scope."
_INFORMATIONAL = re.compile(
    r"^(?:what|why|when|where|who|which|how (?:does|do|can|should|many|much|to)|"
    r"is|are|explain|describe|define|list|tell me|"
    r"什么|为什么|怎么|如何|请解释|解释一下|告诉我|有何|哪[些个里])\b",
    re.I,
)
_ACTION = re.compile(
    r"^(?:(?:please|then|also|now|could you|can you|would you|i need you to|i want you to)\s+)*"
    r"(?:implement|fix|repair|build|create|write|add|update|edit|modify|refactor|"
    r"migrate|integrate|deploy|configure|debug|verify|review|test|run|inspect|deliver|"
    r"finish|audit|investigate|design|generate|convert|compare|summarize|translate)\b",
    re.I,
)
_ZH_ACTION = re.compile(r"^(?:请|麻烦|帮我|给我|能否|可以|你能|你可以|把|将|再|也|继续|\s)*"
                        r"(?:实现|修[复改]|加[入上]|添加|编写|写|改|生成|构建|创建|部署|"
                        r"配置|重构|补[齐上充]|验证|测试|运行|排查|完成|检查|更新|制作|迁移)")
_ZH_QUESTION = re.compile(r"^(?:请问|什么|为什么|怎么|如何|解释|告诉我|几点|哪)")
_SIMPLE_ACTION = re.compile(r"^(?:please\s+)?(?:translate|summarize|define|explain)\b", re.I)


def _substantial(prompt: str) -> bool:
    if not prompt or prompt.startswith("/") or _SIMPLE_ACTION.match(prompt):
        return False
    lines = [line.strip() for line in prompt.splitlines() if line.strip()]
    actionable = any(
        _ACTION.match(line) or _ZH_ACTION.match(line)
        for line in (re.sub(r"^(?:[-*]|\d+[.)])\s+", "", line) for line in lines)
    )
    if actionable:
        return True
    if _INFORMATIONAL.match(prompt) or _ZH_QUESTION.match(prompt) or prompt.endswith(("?", "？")):
        return False
    return len(lines) >= 3 and len(prompt) >= 120


def _style_rules(session: dict) -> list[bool]:
    if "_agent_style_rules" not in session:
        try:
            with (codex_home() / "AGENTS.md").open(encoding="utf-8-sig", errors="replace") as stream:
                text = stream.read(64 * 1024)
        except (OSError, RuntimeError, ValueError):
            text = ""
        session["_agent_style_rules"] = [bool(pattern.search(text)) for pattern, _ in _RULES]
    return session["_agent_style_rules"]


def build_session_start_context(payload: dict, session: dict, cfg: dict,
                                exec_ctx: ExecutionContext) -> str | None:
    if exec_ctx.disabled or not cfg["modules"]["dynamicContext"]:
        return None
    _style_rules(session)
    limit = cfg["limits"]["maxContextChars"]
    task = session["task"]
    if (payload.get("source") in {"compact", "resume", "fork"}
            and cfg["modules"]["taskLedger"] and task["status"] == "active"):
        sections = [("Goal Anchor", task["goal"])]
        for key, label in (("pending_items", "Pending"), ("acceptance_criteria", "Acceptance"),
                           ("blockers", "Blockers"), ("decisions", "Decisions")):
            if task[key]:
                sections.append((label, " | ".join(task[key][:3])))
        suffix = "\n" + _SCOPE if exec_ctx.is_delegated else ""
        budget = limit - len(suffix) - sum(len(label) + 3 for label, _ in sections)
        per_section = max(1, budget // len(sections))
        anchor = "\n".join(f"{label}: {short_text(value, per_section)}" for label, value in sections)
        return (anchor + suffix)[:limit]
    anchor = "Codex Enhanced is active for this session."
    if exec_ctx.is_delegated:
        anchor += "\n" + _SCOPE
    return anchor[:limit]


def build_user_prompt_context(payload: dict, session: dict, cfg: dict,
                              exec_ctx: ExecutionContext) -> str | None:
    modules = cfg["modules"]
    if exec_ctx.disabled or not (modules["intentEngine"] or modules["dynamicContext"]):
        return None
    prompt = payload.get("prompt")
    if not isinstance(prompt, str):
        return None
    prompt = re.sub(r"^\[CE:delegated\]\s*", "", prompt.strip(), flags=re.I)
    if not _substantial(prompt):
        return None
    covered = _style_rules(session)
    lines = [line for (_, line), present in zip(_RULES, covered) if not present]
    if exec_ctx.is_delegated:
        lines.insert(0, _SCOPE)
    if not lines:
        return None
    limit = cfg["limits"]["maxContextChars"]
    selected = []
    for line in lines:
        if sum(len(item) + 1 for item in selected) + len(line) <= limit:
            selected.append(line)
    return "\n".join(selected) or None
