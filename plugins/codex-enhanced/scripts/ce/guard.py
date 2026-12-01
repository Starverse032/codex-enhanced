"""Classify tool activity and interrupt repeated unsuccessful approaches."""
from __future__ import annotations

import ntpath
import posixpath
import re
import time
from dataclasses import dataclass

from .ledger import fingerprint, record_verification, short_text

_EDIT_TOOLS = {"apply_patch", "edit", "write", "edit_file", "write_file", "multi_edit"}
_READ_TOOLS = {"read", "read_file", "read_text_file", "read_multiple_files", "grep",
               "glob", "search", "search_files", "list_directory"}
_POLL_TOOLS = {"poll", "poll_job", "write_stdin", "wait_agent", "wait_job"}
_SHELL_TOOLS = {"bash", "shell", "shell_command", "exec_command", "powershell"}
_READ_COMMANDS = {
    "rg", "grep", "findstr", "ls", "dir", "cat", "type", "head", "tail", "sed",
    "get-content", "get-item", "get-childitem", "select-string", "select-object",
    "where-object", "sort-object", "format-table", "format-list", "test-path",
    "pwd", "get-location", "wc", "less", "more", "stat", "find",
}
_VERIFY_COMMANDS = {"pytest", "unittest", "ruff", "mypy", "tsc", "pyright",
                    "build_dist", "compileall", "py_compile", "ctest", "tox", "nox",
                    "get-filehash", "sha256sum", "shasum"}
_DOC_EXTENSIONS = {".md", ".markdown", ".txt", ".rst", ".adoc", ".csv", ".tsv", ".log"}
_VERIFY_SUBCOMMANDS = {
    "npm": {"test", "build"}, "pnpm": {"test", "build", "lint", "typecheck"},
    "yarn": {"test", "build", "lint", "typecheck"}, "cargo": {"test", "check", "build", "clippy"},
    "go": {"test", "vet", "build"}, "dotnet": {"test", "build"},
    "make": {"test", "check", "build", "lint"},
}
_SHELL_PARTS = re.compile(r"""'(?:[^']|'')*'|"(?:\\.|[^"\\])*"|\\.|\r?\n|&&|\|\||[;|]""")
_SHELL_WORDS = re.compile(r"""(?:'(?:[^']|'')*'|"(?:\\.|[^"\\])*"|[^\s'"])+""")
_PATCH_FILES = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.M)
_EXIT_CODE = re.compile(
    r"^(?:process (?:exited with(?: code)?|exit code)|exit(?:ed with)?(?: code)?|return code)"
    r"\s*[:=]?\s*(-?\d+)\b", re.I | re.M,
)
_ERROR_HEADER = re.compile(
    r"^\s*(?:error\s*:|error\b.*\b(?:code|failed)\b|"
    r"failed to\b|traceback \(most recent call last\)|"
    r"apply_patch (?:verification )?failed\b|patch failed\b|aborted\b)", re.I,
)


@dataclass(frozen=True)
class _ToolCall:
    signature: str
    kind: str
    label: str
    files: tuple[str, ...]


def _shell_segments(command: str) -> list[str]:
    segments = []
    start = 0
    for match in _SHELL_PARTS.finditer(command):
        part = match.group()
        if part in {";", "&&", "||", "|", "\n", "\r\n"}:
            segments.append(command[start:match.start()])
            start = match.end()
    segments.append(command[start:])
    return [part.strip() for part in segments if part.strip()]


def _command_words(segment: str) -> list[str]:
    words = [word.strip("'\"") for word in _SHELL_WORDS.findall(segment)]
    while words and (words[0] in {"&", "command", "npx"} or
                     re.fullmatch(r"[A-Za-z_]\w*=.*", words[0])):
        words.pop(0)
    if words[:2] in (["uv", "run"], ["poetry", "run"]):
        words = words[2:]
    return words


def _executable(word: str) -> str:
    name = ntpath.basename(word).casefold()
    for suffix in (".exe", ".cmd", ".bat", ".ps1", ".py"):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def _verify_label(words: list[str]) -> str:
    if not words:
        return ""
    name = _executable(words[0])
    args = words[1:]
    if re.fullmatch(r"(?:python(?:3(?:\.\d+)?)?|py)", name):
        args = [arg for arg in args if arg not in {"-B", "-I", "-s", "-S", "-u"}]
        if args and args[0] == "-m":
            return _verify_label(args[1:])
        if args and _executable(args[0]) == "build_dist":
            return "build_dist"
    if name == "node" and any(arg in {"-c", "--check"} for arg in args):
        return "node --check"
    if name == "certutil" and any(arg.casefold() == "-hashfile" for arg in args):
        return "certutil -hashfile"
    if name in _VERIFY_COMMANDS:
        return name
    if name in {"npm", "pnpm", "yarn"} and args[:1] == ["run"]:
        args = args[1:]
        if name == "npm" and args[:1] in (["lint"], ["typecheck"]):
            return "npm run " + args[0]
    if args and args[0] in _VERIFY_SUBCOMMANDS.get(name, ()):
        return f"{name} {args[0]}"
    return ""


def _is_poll(words: list[str]) -> bool:
    if not words:
        return False
    return (_executable(words[0]) in {
        "sleep", "start-sleep", "wait", "wait-process", "get-job", "receive-job",
        "get-process", "poll",
    } or words[:2] in (["kubectl", "wait"], ["gh", "run"]) and
        (words[0] == "kubectl" or words[2:3] in (["watch"], ["view"])))


def _is_read(words: list[str]) -> bool:
    if not words:
        return False
    if any(">" in word or "$(" in word or chr(96) in word for word in words):
        return False
    name = _executable(words[0])
    if name == "git":
        return words[1:2] in (["status"], ["diff"], ["show"], ["log"], ["ls-files"], ["grep"])
    if name == "sed":
        return "-n" in words[1:] and not any(
            re.search(r"(?:^-.*i|[; ](?:w|e)\s)", word) for word in words[1:]
        )
    if name == "find":
        return not {"-delete", "-exec", "-execdir", "-ok", "-okdir"}.intersection(words)
    return name in _READ_COMMANDS


def _path_key(path: str, cwd: str) -> str:
    if ntpath.splitdrive(path)[0] or ntpath.splitdrive(cwd)[0] or "\\" in path:
        return ntpath.normcase(ntpath.normpath(ntpath.join(cwd, path)))
    return posixpath.normpath(posixpath.join(cwd, path))


def _normalized_command(command: str) -> str:
    # Keep newlines, quoted whitespace, escapes and shell operators significant.
    chunks = []
    start = 0
    for match in _SHELL_PARTS.finditer(command):
        chunks.extend((re.sub(r"[ \t]+", " ", command[start:match.start()]), match.group()))
        start = match.end()
    chunks.append(re.sub(r"[ \t]+", " ", command[start:]))
    return "".join(chunks).strip()


def _classify(payload: dict) -> _ToolCall:
    tool_name = str(payload.get("tool_name") or "tool").casefold()
    name = tool_name.rsplit("__", 1)[-1]
    tool_input = payload.get("tool_input")
    args = tool_input if isinstance(tool_input, dict) else {}
    command = args.get("command", args.get("cmd", tool_input))
    if isinstance(command, list) and all(isinstance(word, str) for word in command):
        # Treat argv entries as literal words.
        command = " ".join("'" + word.replace("'", "''") + "'" for word in command)
    command = command if isinstance(command, str) else ""
    target = next((args[key] for key in ("file_path", "path", "filename", "target")
                   if isinstance(args.get(key), str)), "")
    cwd = str(args.get("workdir") or payload.get("tool_cwd") or payload.get("cwd") or "")
    kind, label, files = "generic", short_text(name, 100), ()
    canonical = tool_input
    if name in _EDIT_TOOLS:
        patch = command or args.get("patch", "")
        paths = [a or b for a, b in _PATCH_FILES.findall(patch)] if isinstance(patch, str) else []
        files = tuple(dict.fromkeys(path.strip() for path in [target, *paths] if path.strip()))
        canonical = sorted(_path_key(path, cwd) for path in files) if files else tool_input
        kind = "edit"
    elif name in _SHELL_TOOLS and command:
        canonical = _normalized_command(command)
        words = [_command_words(part) for part in _shell_segments(command)]
        checks = list(dict.fromkeys(check for part in words if (check := _verify_label(part))))
        if checks:
            kind, label = "verification", " / ".join(checks)
        elif any(_is_poll(part) for part in words):
            kind = "poll"
        elif words and all(_is_read(part) for part in words):
            kind = "read"
    elif name in _READ_TOOLS:
        canonical = dict(args)
        for key in ("file_path", "path", "filename", "target"):
            if isinstance(args.get(key), str):
                canonical[key] = _path_key(args[key], cwd)
        if not args:
            canonical = tool_input
        kind = "read"
    elif name in _POLL_TOOLS and not (name == "write_stdin" and args.get("chars")):
        kind = "poll"
        canonical = args.get("session_id", args.get("id", tool_input))
    if name in _SHELL_TOOLS:
        tool_name = "shell"
    return _ToolCall(fingerprint((tool_name, _path_key(cwd, ""), canonical)), kind, label, files)


def _response_text(response) -> str:
    if isinstance(response, str):
        return response[:1500]
    if isinstance(response, dict):
        for key in ("output", "text", "stdout"):
            if isinstance(response.get(key), str):
                return response[key][:1500]
    return ""


def tool_failed(payload: dict) -> bool:
    """Read structured errors or the exit-code header emitted by Codex shell tools."""
    response = payload.get("tool_response", payload.get("tool_result"))
    for fields in (payload, response):
        if not isinstance(fields, dict):
            continue
        if (fields.get("success") is False or fields.get("is_error") or
                fields.get("isError") or fields.get("error") or
                str(fields.get("status", "")).casefold() in {"error", "failed", "cancelled"}):
            return True
        for key in ("exit_code", "exitCode", "returncode", "return_code"):
            code = fields.get(key)
            if (type(code) is int or isinstance(code, str) and re.fullmatch(r"-?\d+", code)):
                return int(code) != 0
    text = _response_text(response)
    header = re.split(r"(?im)^(?:final )?output:\s*", text, maxsplit=1)[0]
    exit_code = _EXIT_CODE.search(header)
    if exit_code:
        return int(exit_code.group(1)) != 0
    return bool(_ERROR_HEADER.match(text))


def _count(counts: dict, key: str) -> int:
    count = counts.pop(key, 0) + 1
    if len(counts) >= 256:
        del counts[next(iter(counts))]
    counts[key] = count
    return count


def _nudge(session: dict, message: str) -> dict:
    session["metrics"]["nudges"] += 1
    return {"additionalContext": message}


def handle_pre_tool_use(payload: dict, session: dict, cfg: dict) -> dict:
    if not cfg["modules"]["executionGuard"]:
        return {}
    call = _classify(payload)
    state = session["guard_state"]
    limits, settings = cfg["limits"], cfg["guard"]
    failures = state["fail_streaks"].get(call.signature, 0)
    if (call.kind not in {"read", "poll"} and failures >= limits["maxIdenticalFailedRetries"]
            and settings["blockRepeatFailures"]):
        session["metrics"]["blocked_repeats"] += 1
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "This tool and target already failed repeatedly. Check the first error "
                "and change the command, target, or underlying files before retrying."
            ),
        }}
    if call.kind == "read":
        repeats = _count(state["read_counts"], call.signature) - 1
        if settings["nudgeRedundantReads"] and repeats >= limits["maxRedundantReads"]:
            return _nudge(session, "This read keeps returning the same evidence. "
                                   "Use the earlier result or narrow the query.")
    if call.kind == "poll":
        repeats = _count(state["poll_counts"], call.signature) - 1
        if settings["nudgePollingLoops"] and repeats >= limits["maxPollingLoops"]:
            return _nudge(session, "This status check is repeating. Use a longer wait "
                                   "or do independent work until the status can change.")
    if failures >= 2:
        return _nudge(session, "This tool and target have failed repeatedly. Inspect "
                               "the first error and try a different approach.")
    return {}


def _is_doc_only_edit(files: tuple[str, ...]) -> bool:
    if not files:
        return False
    return all(posixpath.splitext(ntpath.basename(path).casefold())[1] in _DOC_EXTENSIONS for path in files)


def handle_post_tool_use(payload: dict, session: dict, cfg: dict, *, failed: bool | None = None) -> dict:
    call = _classify(payload)
    if failed is None:
        failed = tool_failed(payload)
    state, turn, task = session["guard_state"], session["turn_state"], session["task"]
    enabled = cfg["modules"]["executionGuard"]
    if enabled:
        state["recent_calls"].append({"signature": call.signature, "kind": call.kind, "failed": failed})
        del state["recent_calls"][:-64]
        if failed:
            _count(state["fail_streaks"], call.signature)
        else:
            state["fail_streaks"].pop(call.signature, None)
    turn["consecutive_failures"] = turn["consecutive_failures"] + 1 if failed else 0
    if call.kind == "edit" and not failed:
        turn["edits_in_turn"] += 1
        turn["commands_after_last_edit"] = 0
        turn["verification_prompted_at_edits"] = None
        if not _is_doc_only_edit(call.files):
            turn["code_edits_in_turn"] = turn.get("code_edits_in_turn", 0) + 1
            turn["unverified_edits"] += 1
            turn["last_verification_passed"] = None
            turn["last_verification_summary"] = ""
        for key in ("fail_streaks", "read_counts", "poll_counts"):
            state[key].clear()
        paths = [short_text(path, 1000) for path in call.files]
        task["modified_files"] = list(dict.fromkeys(task["modified_files"] + paths))[-100:]
        if task["status"] == "active":
            task["updated_at"] = time.time()
    elif call.kind == "verification":
        record_verification(session, not failed, f"{call.label}: {'failed' if failed else 'passed'}")
    elif not failed and str(payload.get("tool_name") or "").casefold().rsplit("__", 1)[-1] in _SHELL_TOOLS:
        if call.kind == "generic":
            turn["commands_after_last_edit"] = turn.get("commands_after_last_edit", 0) + 1
    if failed and enabled:
        if call.kind == "verification":
            return _nudge(session, "Verification failed. Inspect the first failing check, "
                                   "fix its cause, and rerun that check.")
        return _nudge(session, "The tool call failed. Inspect its first error and correct "
                               "the inputs or use another approach before retrying.")
    return {}
