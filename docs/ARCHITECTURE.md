# Architecture

Codex Enhanced (CE) v3 is a pure-tool Codex plugin (`plugin.json` + `mcp.json` + `assets/panel.html` + `.agents/plugins/marketplace.json`) backed by a pure Python 3.10+ standard-library runtime.

## Component Overview

```text
Codex Runtime (Desktop / CLI)
  │
  └─► Stdio MCP Server (scripts/mcp_server.py)
        ├─► antigravity_backend.py   Dual official backends:
        │                             1) desktop-sidecar (enqueue to ~/.agent-bridge -> Antigravity Sidecar)
        │                             2) agy-cli (fallback: agy --input-format stream-json --output-format stream-json)
        ├─► antigravity_sessions.py  Read-only transcript.jsonl parser + snapshot/detail aggregator
        ├─► bridge_store.py          Shared cross-harness SQLite store (~/.agent-bridge/bridge-v1.sqlite3)
        └─► assets/panel.html        Google Material Design 3 MCP App UI (global sidebar + thread panel)
```

## Key Design Decisions

1. **Zero Hooks, Zero Built-in Prompts**: CE v3 ships no `hooks.json`, `skills/`, or prompt injection logic. Models call Antigravity strictly as standard MCP tools with verbatim prompt passthrough.
2. **Official-Only Antigravity Integration**: Desktop sync delegates exclusively through Antigravity's official Plugin Sidecar (`ConversationService` + `agentapi`); CLI fallback uses official `agy` streaming JSON mode.
3. **OpenAI MCP Extensions UI**: Dedicated tools expose `openai/ui` `global` (`antigravity_sidebar`) and `thread` (`antigravity_panel`) entrypoints backed by `ui://codex-enhanced/antigravity-monitor.html`.
