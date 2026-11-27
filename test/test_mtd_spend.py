#!/usr/bin/python3
"""Unit tests for Agents+ mtd_spend.py and QML UI safety."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
import mtd_spend  # noqa: E402


class TestMtdSpend(unittest.TestCase):
  def test_parse_agy_usage_tsv(self) -> None:
    sample = (
      "Gemini Models\tWeekly Limit Remaining\t74%\t2026-12-04T10:26:21Z\n"
      "Gemini Models\tFive Hour Limit Remaining\t95%\t2026-11-27T20:26:21Z\n"
      "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
    )
    limits = mtd_spend.parse_agy_usage_output(sample)
    self.assertEqual(len(limits), 2)
    self.assertEqual(limits[0]["title"], "Weekly")
    self.assertAlmostEqual(limits[0]["percent"], 0.26)
    self.assertEqual(limits[0]["resetsAt"], "2026-12-04T10:26:21+00:00")
    self.assertEqual(limits[1]["title"], "Session")
    self.assertAlmostEqual(limits[1]["percent"], 0.05)
    self.assertEqual(limits[1]["resetsAt"], "2026-11-27T20:26:21+00:00")

  def test_parse_agy_usage_tty(self) -> None:
    sample = (
      "Quota:\n"
      "Gemini Models          Weekly Limit Remaining     75%   2026-12-04 05:26 EST\n"
      "Gemini Models          Five Hour Limit Remaining  1%    2026-11-27 10:26 EST\n"
    )
    limits = mtd_spend.parse_agy_usage_output(sample)
    self.assertEqual(len(limits), 2)
    self.assertAlmostEqual(limits[0]["percent"], 0.25)
    self.assertAlmostEqual(limits[1]["percent"], 0.99)
    self.assertTrue(limits[0]["resetsAt"].startswith("2026-12-04T05:26:00"))

  def test_pricing_overrides(self) -> None:
    overrides = {"custom-model": (10.0, 20.0, 1.0, 2.0)}
    cost = mtd_spend.token_cost("claude", "custom-model", 1_000_000, 500_000, 1_000_000, 0, overrides)
    self.assertAlmostEqual(cost, 21.0)

  def test_collectors_and_schema_guard(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      cache = Path(tmp) / "omarchy" / "agent-usage"
      cache.mkdir(parents=True)
      # Valid claude index + deduplication check
      (cache / "claude-index-test.json").write_text(
        json.dumps({
          "files": {
            "a.jsonl": {
              "records": [
                ["k1", "claude-opus-5-5", "2026-11-10", 1_000_000, 100_000, 0, 0],
                ["k1", "claude-opus-5-5", "2026-11-10", 1_000_000, 200_000, 0, 0],
                ["k2", "claude-opus-5-5", "2026-10-10", 1_000_000, 100_000, 0, 0],
              ]
            }
          }
        }),
        encoding="utf-8",
      )
      # Bad claude index triggers warning without crashing
      (cache / "claude-index-bad.json").write_text(json.dumps({"unexpected": True}), encoding="utf-8")

      # Valid codex rollouts
      (cache / "codex-rollouts-test.json").write_text(
        json.dumps({
          "files": {
            "r1": {
              "provider": "openai",
              "days": {
                "2026-11-12": {"gpt-6.1-sol": [1_000_000, 100_000, 0, 0, 12]},
                "2026-10-12": {"gpt-6.1-sol": [9_000_000, 900_000, 0, 0, 99]},
              },
            }
          }
        }),
        encoding="utf-8",
      )

      # Fireworks usage
      (cache / "fireworks-usage-test.json").write_text(
        json.dumps({
          "serverlessCosts": [
            {
              "startTime": "2026-11-15T12:00:00Z",
              "modelName": "accounts/fireworks/models/kimi-k3",
              "uncachedPromptTokens": "1000000",
              "cachedPromptTokens": "0",
              "completionTokens": "1000000",
              "costNanoUsd": 0,
            }
          ]
        }),
        encoding="utf-8",
      )

      with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
        warnings: list[str] = []
        claude = mtd_spend.collect_claude("2026-11", {}, warnings)
        codex = mtd_spend.collect_codex("2026-11", {}, warnings)
        fw = mtd_spend.collect_fireworks("2026-11", {})

      self.assertEqual(claude["requests"], 1)
      self.assertAlmostEqual(claude["costUsd"], 10.0)
      self.assertTrue(any("claude-index" in w for w in warnings))
      self.assertEqual(codex["requests"], 12)
      self.assertAlmostEqual(codex["costUsd"], 4.0)
      self.assertAlmostEqual(fw["costUsd"], 3.1)

  def test_qml_plain_text_safety(self) -> None:
    panel = (REPO_ROOT / "Panel.qml").read_text(encoding="utf-8")
    # Every custom Text block we added inside RemainingLimit and modelRow must use Text.PlainText.
    rem_start = panel.index("component RemainingLimit:")
    rem_end = panel.index("component CompactLimit:")
    rem_block = panel[rem_start:rem_end]
    text_blocks = re.findall(r"\bText\s*\{[^}]*\}", rem_block, flags=re.S)
    self.assertGreaterEqual(len(text_blocks), 3)
    for block in text_blocks:
      self.assertIn("textFormat: Text.PlainText", block)

    usage_tab = (REPO_ROOT / "UsageTab.qml").read_text(encoding="utf-8")
    tab_texts = re.findall(r"\bText\s*\{[^}]*\}", usage_tab, flags=re.S)
    self.assertGreaterEqual(len(tab_texts), 10)
    for block in tab_texts:
      self.assertIn("textFormat: Text.PlainText", block)

  def test_build_windows_aggregates_all_six_windows(self) -> None:
    from datetime import date
    with tempfile.TemporaryDirectory() as tmp:
      cache = Path(tmp) / "omarchy" / "agent-usage"
      cache.mkdir(parents=True)
      (cache / "codex-rollouts-test.json").write_text(
        json.dumps({
          "files": {
            "r1": {
              "provider": "openai",
              "days": {
                "2026-11-27": {"gpt-6.1-sol": [1_000_000, 100_000, 0, 0, 2]},
                "2026-11-10": {"gpt-6.1-sol": [1_000_000, 100_000, 0, 0, 2]},
                "2026-10-15": {"gpt-6.1-sol": [1_000_000, 100_000, 0, 0, 2]},
              },
            }
          }
        }),
        encoding="utf-8",
      )
      with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": tmp, "AGY_DIR": tmp}):
        wins = mtd_spend.build_windows(date(2026, 11, 27), {}, [])
      self.assertEqual(sorted(wins.keys()), ["1y", "30d", "6m", "7d", "mtd", "today"])
      self.assertAlmostEqual(wins["today"]["costUsd"], 4.0)
      self.assertAlmostEqual(wins["mtd"]["costUsd"], 8.0)
      self.assertAlmostEqual(wins["6m"]["costUsd"], 12.0)
      self.assertEqual(len(wins["7d"]["days"]), 7)
      self.assertEqual(len(wins["6m"]["days"]), 26)


if __name__ == "__main__":
  unittest.main()
