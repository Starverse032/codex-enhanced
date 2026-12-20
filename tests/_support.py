"""Shared isolated test harness for Codex Enhanced v3."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "codex-enhanced"
SCRIPTS = PLUGIN / "scripts"
CLI = SCRIPTS / "ce_cli.py"
MCP = SCRIPTS / "mcp_server.py"

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


class IsolatedCETestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="ce-v3-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "data"
        self.bridge = self.root / "bridge"
        self.codex = self.root / "codex-home"
        self.home = self.root / "home"
        self.ag_app = self.root / "ag-app"
        self.ag_cfg = self.root / "ag-config"
        self.repo = self.root / "repo"
        for p in (self.data, self.bridge, self.codex, self.home, self.ag_app, self.ag_cfg, self.repo):
            p.mkdir(parents=True, exist_ok=True)
        env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "COMSPEC", "SystemDrive", "ProgramData") if key in os.environ}
        env.update({
            "CODEX_ENHANCED_DATA": str(self.data),
            "AGENT_BRIDGE_DIR": str(self.bridge),
            "CODEX_HOME": str(self.codex),
            "PLUGIN_ROOT": str(PLUGIN),
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "ANTIGRAVITY_APP_DATA_DIR": str(self.ag_app),
            "ANTIGRAVITY_CONFIG_DIR": str(self.ag_cfg),
            "PATH": os.environ.get("PATH", ""),
            "PYTHONNOUSERSITE": "1",
        })
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
