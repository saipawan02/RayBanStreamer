"""Standalone MCP server calibration checks."""
import importlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


class TonyPiMCPTests(unittest.TestCase):
    def test_mcp_head_rejects_out_of_range_targets_before_http(self):
        repo = Path(__file__).resolve().parents[2]
        with patch.object(sys, "path", [str(repo), *sys.path]):
            mcp_module = importlib.import_module("tonypi_mcp")
        with patch.object(mcp_module, "_request_json") as request:
            self.assertFalse(mcp_module.move_head(999, 1500)["ok"])
            self.assertFalse(mcp_module.move_head(1500, 2001)["ok"])
            request.assert_not_called()
