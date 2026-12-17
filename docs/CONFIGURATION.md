# Configuration

Configuration is stored at `$CODEX_ENHANCED_DATA/config.json` (or `$CODEX_HOME/plugins/data/codex-enhanced-local/codex-enhanced/config.json` when installed from the local marketplace, overridable via `CODEX_ENHANCED_CONFIG`).

Default `plugins/codex-enhanced/config/defaults.json`:

```json
{
  "antigravity": {
    "backend": "auto",
    "model": "",
    "effort": "",
    "mode": "",
    "sandbox": false,
    "maxParallelRuns": 10,
    "defaultTimeoutSeconds": 900,
    "stateDir": "",
    "bridgeDir": ""
  },
  "logging": {
    "level": "info",
    "redactSensitive": true
  }
}
```

- `antigravity.backend`: `"auto"` (prefer Antigravity Desktop Sidecar when alive, fall back to `agy` CLI), `"desktop"`, or `"cli"`.
- `antigravity.bridgeDir`: Override `~/.agent-bridge` (also configurable via `AGENT_BRIDGE_DIR`).
