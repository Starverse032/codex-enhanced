# Compatibility

- **Codex Desktop & Codex CLI**: Supports `mcp.json` stdio MCP server (`antigravity`), native `_meta.threadId`/`sessionId` caller attribution, and OpenAI MCP Extensions (`ui://`, `openai/ui` `global` & `thread` entrypoints, `openai/occludingRects`, `openai/files/open`).
- **Google Antigravity**:
  - **Desktop Sync**: Requires `antigravity-efficiency` v5+ with `antigravity-efficiency/bridge` sidecar enabled in `~/.gemini/config/config.json`.
  - **CLI Fallback**: Requires official `agy` CLI authenticated via `agy login` or interactive `agy`.
- **Upgrading from CE v1 / v2**: Running `install` or `uninstall` automatically strips legacy `ce_hook.py` entries from `$CODEX_HOME/hooks.json` while preserving all non-CE hooks.
