"""Classify tool activity and interrupt repeated unsuccessful approaches."""
from __future__ import annotations

import ntpath
import posixpath
import re
import time
from dataclasses import dataclass

from .ledger import fingerprint, record_verification, redact_text, short_text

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
_SHELL_PARTS = re.compile(r"""'(?:[^']|'')*'|"(?:\\.|[^"\\])*"|\\.|\r?\n|&&|\|\||[;|]|(?<![<>])&""")
_SHELL_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "\n", "\r\n"})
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
    cwd: str
    single_command: bool = False
    script: str = ""


def _shell_segments(command: str) -> list[str]:
    segments = []
    start = 0
    for match in _SHELL_PARTS.finditer(command):
        part = match.group()
        if part in _SHELL_SEPARATORS:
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
    if any(arg in {"--version", "--help", "-h", "-V"} for arg in args):
        return ""
    if name == "pytest" and any(arg in {
        "--collect-only", "--collectonly", "--co", "--fixtures", "--funcargs",
        "--fixtures-per-test", "--markers", "--setup-plan",
    } for arg in args):
        return ""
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


def _path_module(*paths: str):
    if any(ntpath.splitdrive(path)[0] or "\\" in path for path in paths):
        return ntpath
    return posixpath


def _path_key(path: str, cwd: str) -> str:
    style = _path_module(path, cwd)
    return style.normcase(style.normpath(style.join(cwd, path)))


def _within_workspace(cwd: str, workspace: str) -> bool:
    if not cwd or not workspace:
        return True
    style = _path_module(cwd, workspace)
    root = style.normcase(style.normpath(workspace))
    target = style.normcase(style.normpath(style.join(root, cwd)))
    try:
        return style.commonpath((root, target)) == root
    except ValueError:
        return False


def _tool_name(payload: dict) -> str:
    return str(payload.get("tool_name") or "tool").casefold().rsplit("__", 1)[-1]


def _direct_script(words: list[str]) -> str:
    """Recognize a direct rerun of an edited script, not generic shell housekeeping."""
    if not words:
        return ""
    name = _executable(words[0])
    if re.fullmatch(r"(?:python(?:3(?:\.\d+)?)?|py|node|bash|sh|pwsh|powershell)", name):
        args = [arg for arg in words[1:] if arg not in {"-B", "-I", "-u", "-File", "-file", "--"}]
        target = args[0] if args else ""
    else:
        target = words[0]
    if target.startswith("-"):
        return ""
    extension = posixpath.splitext(ntpath.basename(target).casefold())[1]
    return target if extension in {".py", ".sh", ".js", ".mjs", ".cjs", ".ps1", ".bat", ".cmd"} else ""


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
    name = _tool_name(payload)
    tool_input = payload.get("tool_input")
    args = tool_input if isinstance(tool_input, dict) else {}
    command = args.get("command", args.get("cmd", tool_input))
    if isinstance(command, list) and all(isinstance(word, str) for word in command):
        # Treat argv entries as literal words.
        command = " ".join("'" + word.replace("'", "''") + "'" for word in command)
    command = command if isinstance(command, str) else ""
    target = next((args[key] for key in ("file_path", "path", "filename", "target")
                   if isinstance(args.get(key), str)), "")
    cwd = str(payload.get("tool_cwd") or payload.get("cwd") or "")
    workdir = args.get("workdir")
    if isinstance(workdir, str) and workdir:
        cwd = _path_key(workdir, cwd)
    kind, label, files = "generic", short_text(name, 100), ()
    single_command, script = False, ""
    canonical = tool_input
    if name in _EDIT_TOOLS:
        patch = command or args.get("patch", "")
        paths = [a or b for a, b in _PATCH_FILES.findall(patch)] if isinstance(patch, str) else []
        files = tuple(dict.fromkeys(path.strip() for path in [target, *paths] if path.strip()))
        # Target equality is not patch equality. Only identical edits may be denied.
        canonical = (sorted(_path_key(path, cwd) for path in files), tool_input)
        kind = "edit"
    elif name in _SHELL_TOOLS and command:
        canonical = _normalized_command(command)
        stripped = command.strip()
        words = [_command_words(part) for part in _shell_segments(stripped)]
        # Pipelines, fallbacks, background jobs, and multiple commands can
        # return an exit code from a different command. A leading PowerShell
        # call operator (&) is the exception.
        single_command = len(words) == 1 and all(
            token.group() not in _SHELL_SEPARATORS or (token.group() == "&" and token.start() == 0)
            for token in _SHELL_PARTS.finditer(stripped)
        )
        checks = list(dict.fromkeys(check for part in words if (check := _verify_label(part))))
        if checks:
            kind, label = "verification", " / ".join(checks)
        elif any(_is_poll(part) for part in words):
            kind = "poll"
        elif words and all(_is_read(part) for part in words):
            kind = "read"
        elif single_command:
            script = _direct_script(words[0])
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
    signature = fingerprint((payload.get("agent_id") or None, tool_name, _path_key(cwd, ""), canonical))
    return _ToolCall(signature, kind, label, files, cwd, single_command, script)


def _response_text(response) -> str:
    if isinstance(response, str):
        return response[:1500]
    if isinstance(response, dict):
        for key in ("output", "text", "stdout"):
            if isinstance(response.get(key), str):
                return response[key][:1500]
    return ""


def tool_outcome(payload: dict) -> bool | None:
    """Separate observed failure/success from output with no reliable exit status."""
    response = payload.get("tool_response", payload.get("tool_result"))
    records = [fields for fields in (payload, response) if isinstance(fields, dict)]
    # A skipped, unfinished, or interrupted run is neither a successful
    # check nor evidence that the code was rejected by a completed test.
    if any(str(fields.get("status", "")).casefold() in {
        "running", "in_progress", "started", "queued", "cancelled", "canceled",
        "interrupted", "timeout", "timed_out", "not_run", "skipped", "status_unknown",
    } for fields in records):
        return None
    has_zero_exit, has_success = False, False
    for fields in records:
        status = str(fields.get("status", "")).casefold()
        if (fields.get("success") is False or fields.get("is_error") or
                fields.get("isError") or fields.get("error") or
                status in {"error", "failed"}):
            return False
        has_success = has_success or fields.get("success") is True
        for key in ("exit_code", "exitCode", "returncode", "return_code"):
            code = fields.get(key)
            if type(code) is int or isinstance(code, str) and re.fullmatch(r"-?\d{1,12}", code):
                if int(code) != 0:
                    return False
                has_zero_exit = True
    # An MCP/adapter's success flag can mean transport success, not shell exit zero.
    shell = _tool_name(payload) in _SHELL_TOOLS
    if has_zero_exit or (has_success and not shell):
        return True
    if shell:
        # Native unified exec can expose just the program's text here. Text
        # like "Error:" or "exit code 1" may be printed by a successful test.
        return None
    text = _response_text(response)
    header = re.split(r"(?im)^(?:final )?output:\s*", text, maxsplit=1)[0]
    exit_code = _EXIT_CODE.search(header)
    if (exit_code and int(exit_code.group(1)) != 0) or _ERROR_HEADER.match(text):
        return False
    # Official unified exec can send only the program's output. Absence of an
    # error header (or even a line printed by the program) does not prove success.
    return None


def _event_turn_id(payload: dict) -> str | None:
    value = payload.get("turn_id")
    return redact_text(value) if isinstance(value, str) and value else None


def _start_key(payload: dict) -> str | None:
    tool_id = payload.get("tool_use_id")
    return fingerprint((payload.get("agent_id") or None, tool_id)) if isinstance(tool_id, str) and tool_id else None


def _remember_start(payload: dict, session: dict, call: _ToolCall) -> None:
    key = _start_key(payload)
    if key is None or (call.kind != "edit" and _tool_name(payload) not in _SHELL_TOOLS):
        return
    starts = session.setdefault("_tool_starts", {})
    if key in starts:
        return
    if len(starts) >= 128:
        del starts[next(iter(starts))]
    turn = session["turn_state"]
    starts[key] = {
        "turn_id": _event_turn_id(payload) or turn["turn_id"],
        "turn_generation": session.get("_turn_generation", 0),
        "verification_epoch": turn.get("verification_epoch", 0),
        "task_id": session["task"]["task_id"],
    }


def _take_start(payload: dict, session: dict) -> dict:
    key = _start_key(payload)
    return session.get("_tool_starts", {}).pop(key, {}) if key else {}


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
    call = _classify(payload)
    _remember_start(payload, session, call)
    if not cfg["modules"]["executionGuard"]:
        return {}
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


def handle_post_tool_use(payload: dict, session: dict, cfg: dict, *, outcome: bool | None) -> dict:
    call = _classify(payload)
    state, turn, task = session["guard_state"], session["turn_state"], session["task"]
    start = _take_start(payload, session)
    turn_id = start.get("turn_id", _event_turn_id(payload) or turn["turn_id"])
    epoch = turn.get("verification_epoch", 0)
    origin_epoch = start.get("verification_epoch", epoch)
    current_root = (
        not payload.get("agent_id") and turn_id == turn["turn_id"]
        and (not start or start["turn_generation"] == session.get("_turn_generation", 0))
    )
    in_scope = (not payload.get("tool_target_is_remote")
                and _within_workspace(call.cwd, session["cwd"]))
    same_task = not start or start["task_id"] == task["task_id"]
    eligible = current_root and in_scope and same_task and epoch == origin_epoch
    failed = outcome is False
    enabled = cfg["modules"]["executionGuard"]
    if enabled:
        state["recent_calls"].append({"signature": call.signature, "kind": call.kind, "failed": failed})
        del state["recent_calls"][:-64]
        if failed:
            _count(state["fail_streaks"], call.signature)
        elif outcome is True or call.kind == "edit":
            state["fail_streaks"].pop(call.signature, None)
    if current_root:
        turn["tool_calls_in_turn"] = turn.get("tool_calls_in_turn", 0) + 1
        if in_scope and outcome is not None:
            turn["consecutive_failures"] = turn["consecutive_failures"] + 1 if failed else 0
    if current_root and in_scope and same_task and call.kind == "edit" and not failed:
        # Native apply_patch often returns a plain success string. An edit
        # without known failure could still have changed code and invalidates it.
        turn["edits_in_turn"] += 1
        if not _is_doc_only_edit(call.files):
            turn["code_edits_in_turn"] = turn.get("code_edits_in_turn", 0) + 1
            turn["unverified_edits"] += 1
            turn["verification_epoch"] = epoch + 1
            task["acceptance_revision"] = task.get("acceptance_revision", 0) + 1
            turn["commands_after_last_edit"] = 0
            turn["verification_prompted_at_edits"] = None
            turn["last_verification_passed"] = None
            turn["last_verification_summary"] = ""
            files = [redact_text(_path_key(path, call.cwd)) for path in call.files]
            turn["_last_code_edit_paths"] = files[-100:]
        for key in ("fail_streaks", "read_counts", "poll_counts"):
            state[key].clear()
        paths = [short_text(path, 1000) for path in call.files]
        task["modified_files"] = list(dict.fromkeys(task["modified_files"] + paths))[-100:]
        if task["status"] == "active":
            task["updated_at"] = time.time()
    elif call.kind == "verification" and same_task:
        check_status = outcome if call.single_command else None
        label = {True: "passed", False: "failed", None: "result unknown"}[check_status]
        record_verification(
            session, check_status, f"{call.label}: {label}",
            agent_id=payload.get("agent_id"), turn_id=turn_id,
            tool_use_id=payload.get("tool_use_id"), cwd=call.cwd,
            verification_epoch=origin_epoch, eligible=eligible,
            # Bind exact harness and input (including options/env) and effective cwd.
            # Persist the digest, not the command or its arguments.
            check_key=(fingerprint((payload.get("tool_name"), call.cwd, payload.get("tool_input")))
                       if call.single_command and call.cwd else None),
        )
        if eligible:
            # The tool already attempted a relevant check; with a host that omits
            # exit status, prodding it to rerun under the same host won't prove more.
            turn["commands_after_last_edit"] = turn.get("commands_after_last_edit", 0) + 1
    elif eligible and not failed and call.script:
        script = redact_text(_path_key(call.script, call.cwd))
        if turn.get("_last_code_edit_paths") == [script]:
            turn["commands_after_last_edit"] = turn.get("commands_after_last_edit", 0) + 1
    if failed and enabled:
        if call.kind == "verification" and call.single_command:
            return _nudge(session, "Verification failed. Inspect the first failing check, "
                                   "fix its cause, and rerun that check.")
        return _nudge(session, "The tool call failed. Inspect its first error and correct "
                               "the inputs or use another approach before retrying.")
    return {}
