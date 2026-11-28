#!/usr/bin/python3
"""Compute month-to-date (MTD) spend and per-model breakdown for Omarchy Agents.

Reads Omarchy's already-maintained incremental usage caches for Claude, Codex,
and Fireworks, plus an incremental per-file cache of current-month Antigravity
transcripts, and prints one compact JSON payload to stdout. Zero CLI
subprocesses and zero network calls.

Optional user pricing overrides (USD per 1M tokens) can be placed in:
  ~/.config/omarchy/agents/pricing.json
Format:
  {
    "model-substring-or-exact-name": {
      "input": 3.0, "output": 15.0, "cacheRead": 0.3, "cacheWrite": 3.75
    }
  }
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Default list-price estimates in USD per 1M tokens:
# (input, output, cache_read, cache_write)
# Ordered from most specific substring to most general fallback per provider.
DEFAULT_PRICING: dict[str, list[tuple[str, tuple[float, float, float, float]]]] = {
  "claude": [
    ("opus-4-0", (15.0, 75.0, 1.5, 18.75)),
    ("opus-4-1", (15.0, 75.0, 1.5, 18.75)),
    ("opus", (5.0, 25.0, 0.5, 6.25)),
    ("sonnet", (3.0, 15.0, 0.3, 3.75)),
    ("haiku", (1.0, 5.0, 0.1, 1.25)),
    ("", (3.0, 15.0, 0.3, 3.75)),
  ],
  "codex": [
    ("gpt-6.2-sol", (2.5, 15.0, 0.25, 0.0)),
    ("gpt-6.1-sol", (2.5, 15.0, 0.25, 0.0)),
    ("gpt-6.1-terra", (1.25, 10.0, 0.125, 0.0)),
    ("gpt-5.6-terra", (1.25, 10.0, 0.125, 0.0)),
    ("gpt-6-luna", (0.25, 2.0, 0.025, 0.0)),
    ("codex-auto-review", (0.25, 2.0, 0.025, 0.0)),
    ("mini", (0.25, 2.0, 0.025, 0.0)),
    ("gpt-5.4", (2.5, 10.0, 0.25, 0.0)),
    ("gpt-5", (2.0, 10.0, 0.2, 0.0)),
    ("", (2.0, 10.0, 0.2, 0.0)),
  ],
  "agy": [
    ("neon-high", (2.0, 12.0, 0.2, 0.0)),
    ("neon-medium", (1.25, 10.0, 0.125, 0.0)),
    ("neon", (1.25, 10.0, 0.125, 0.0)),
    ("carbon", (0.3, 2.5, 0.03, 0.0)),
    ("pro", (1.25, 10.0, 0.125, 0.0)),
    ("flash", (0.15, 0.6, 0.015, 0.0)),
    ("", (1.25, 10.0, 0.125, 0.0)),
  ],
  "fireworks": [
    ("kimi-k3.1-pro", (0.9, 3.0, 0.225, 0.0)),
    ("kimi-k3", (0.6, 2.5, 0.15, 0.0)),
    ("qwen3.8-max", (0.9, 2.7, 0.225, 0.0)),
    ("qwen", (0.6, 1.8, 0.15, 0.0)),
    ("glm-5.3-flash", (0.2, 0.8, 0.05, 0.0)),
    ("glm-5.3", (0.6, 2.2, 0.15, 0.0)),
    ("deepseek-v4", (0.56, 1.68, 0.14, 0.0)),
    ("minimax-m3", (0.3, 1.2, 0.075, 0.0)),
    ("nemotron", (0.4, 1.2, 0.1, 0.0)),
    ("gpt-oss", (0.15, 0.6, 0.04, 0.0)),
    ("", (0.5, 1.5, 0.125, 0.0)),
  ],
}

AGY_CACHE_VERSION = 1
AGY_QUOTA_TTL_SEC = 300
CLOUD_CODE_URL = "https://daily-cloudcode-pa.googleapis.com"


def cache_dir() -> Path:
  base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
  return Path(base) / "omarchy" / "agent-usage"


def config_dir() -> Path:
  base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
  return Path(base) / "omarchy" / "agents"


def read_json(path: Path) -> Any:
  try:
    return json.loads(path.read_text(encoding="utf-8"))
  except (OSError, ValueError):
    return None


def write_json_atomic(path: Path, data: Any) -> None:
  try:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".mtd-", suffix=".tmp", dir=str(path.parent))
    try:
      with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
      os.replace(tmp_name, path)
    except OSError:
      try:
        os.unlink(tmp_name)
      except OSError:
        pass
  except OSError:
    pass


def load_pricing_overrides() -> dict[str, tuple[float, float, float, float]]:
  raw = read_json(config_dir() / "pricing.json")
  if not isinstance(raw, dict):
    return {}
  out: dict[str, tuple[float, float, float, float]] = {}
  for key, val in raw.items():
    if not isinstance(val, dict):
      continue
    try:
      out[str(key).lower()] = (
        float(val.get("input", 0.0)),
        float(val.get("output", 0.0)),
        float(val.get("cacheRead", 0.0)),
        float(val.get("cacheWrite", 0.0)),
      )
    except (TypeError, ValueError):
      continue
  return out


def rates_for(
  provider: str,
  model: str,
  overrides: dict[str, tuple[float, float, float, float]],
) -> tuple[float, float, float, float]:
  low = model.lower()
  if low in overrides:
    return overrides[low]
  for pat, rate in overrides.items():
    if pat and pat in low:
      return rate
  for pat, rate in DEFAULT_PRICING.get(provider, [("", (1.0, 5.0, 0.1, 0.0))]):
    if not pat or pat in low:
      return rate
  return (1.0, 5.0, 0.1, 0.0)


def token_cost(
  provider: str,
  model: str,
  inp: int,
  out: int,
  cache_read: int,
  cache_write: int,
  overrides: dict[str, tuple[float, float, float, float]],
) -> float:
  r_in, r_out, r_cr, r_cw = rates_for(provider, model, overrides)
  return (inp * r_in + out * r_out + cache_read * r_cr + cache_write * r_cw) / 1_000_000.0


def num(v: Any) -> int:
  if isinstance(v, bool) or v is None:
    return 0
  try:
    n = int(float(v))
    return n if 0 <= n < 10**14 else 0
  except (TypeError, ValueError, OverflowError):
    return 0


def build_provider_payload(
  provider_id: str,
  name: str,
  model_costs: dict[str, float],
  model_splits: dict[str, list[int]],
  requests: int,
  estimated: bool,
  overrides: dict[str, tuple[float, float, float, float]],
) -> dict[str, Any]:
  models = []
  total = 0.0
  for m, cost in model_costs.items():
    split = model_splits.get(m, [0, 0, 0, 0])
    tok = split[0] + split[1] + split[2] + split[3]
    if cost <= 0 and tok <= 0:
      continue
    total += cost
    r = rates_for(provider_id, m, overrides)
    models.append({
      "name": m,
      "costUsd": round(cost, 4),
      "tokens": tok,
      "inputTokens": split[0],
      "outputTokens": split[1],
      "cacheReadTokens": split[2],
      "cacheWriteTokens": split[3],
      "rates": [r[0], r[1], r[2], r[3]],
    })
  models.sort(key=lambda item: (-item["costUsd"], -item["tokens"], item["name"]))
  return {
    "id": provider_id,
    "name": name,
    "costUsd": round(total, 2),
    "requests": requests,
    "estimated": estimated,
    "models": models,
  }


def add_split(splits: dict[str, list[int]], model: str, inp: int, out: int, cr: int, cw: int) -> None:
  bucket = splits.get(model)
  if bucket is None:
    splits[model] = [inp, out, cr, cw]
  else:
    bucket[0] += inp
    bucket[1] += out
    bucket[2] += cr
    bucket[3] += cw


def collect_claude(
  month_prefix: str,
  overrides: dict[str, tuple[float, float, float, float]],
  warnings: list[str],
) -> dict[str, Any]:
  # Deduplicate across transcripts by record_key, keeping the largest output.
  seen: dict[str, tuple[str, int, int, int, int]] = {}
  schema_warned = False
  for path_str in sorted(glob.glob(str(cache_dir() / "claude-index-*.json"))):
    data = read_json(Path(path_str))
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
      if not schema_warned:
        warnings.append("claude-index cache shape changed")
        schema_warned = True
      continue
    for entry in data["files"].values():
      if not isinstance(entry, dict):
        continue
      records = entry.get("records")
      if not isinstance(records, list):
        continue
      for rec in records:
        if not isinstance(rec, list) or len(rec) < 7 or not isinstance(rec[2], str):
          if not schema_warned:
            warnings.append("claude-index record tuple shape changed")
            schema_warned = True
          continue
        day = rec[2]
        if not day.startswith(month_prefix):
          continue
        rec_key = str(rec[0] or "")
        model = str(rec[1] or "unknown")
        inp = num(rec[3])
        out = num(rec[4])
        cr = num(rec[5])
        cw = num(rec[6])
        if rec_key:
          prev = seen.get(rec_key)
          if prev is not None and out < prev[2]:
            continue
          seen[rec_key] = (model, inp, out, cr, cw)
        else:
          seen[f"anon-{len(seen)}"] = (model, inp, out, cr, cw)

  model_costs: dict[str, float] = defaultdict(float)
  model_splits: dict[str, list[int]] = {}
  for model, inp, out, cr, cw in seen.values():
    model_costs[model] += token_cost("claude", model, inp, out, cr, cw, overrides)
    add_split(model_splits, model, inp, out, cr, cw)

  return build_provider_payload(
    "claude", "Claude Code", model_costs, model_splits, len(seen), True, overrides
  )


def collect_codex(
  month_prefix: str,
  overrides: dict[str, tuple[float, float, float, float]],
  warnings: list[str],
) -> dict[str, Any]:
  model_costs: dict[str, float] = defaultdict(float)
  model_splits: dict[str, list[int]] = {}
  requests = 0
  schema_warned = False

  for path_str in sorted(glob.glob(str(cache_dir() / "codex-rollouts-*.json"))):
    data = read_json(Path(path_str))
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
      if not schema_warned:
        warnings.append("codex-rollouts cache shape changed")
        schema_warned = True
      continue
    for entry in data["files"].values():
      if not isinstance(entry, dict):
        continue
      provider = str(entry.get("provider") or "openai")
      if provider not in ("", "openai"):
        continue
      days = entry.get("days")
      if not isinstance(days, dict):
        continue
      for day, models in days.items():
        if not str(day).startswith(month_prefix) or not isinstance(models, dict):
          continue
        for model, counts in models.items():
          if not isinstance(counts, list) or len(counts) < 4:
            if not schema_warned:
              warnings.append("codex-rollouts model counts shape changed")
              schema_warned = True
            continue
          inp = num(counts[0])
          out = num(counts[1])
          cr = num(counts[2])
          cw = num(counts[3])
          if len(counts) >= 5:
            requests += num(counts[4])
          model_costs[model] += token_cost("codex", model, inp, out, cr, cw, overrides)
          add_split(model_splits, model, inp, out, cr, cw)

  return build_provider_payload(
    "codex", "Codex", model_costs, model_splits, requests, True, overrides
  )


def fireworks_model_name(row: dict[str, Any]) -> str:
  group = row.get("group") if isinstance(row.get("group"), dict) else {}
  raw = group.get("model_name") or row.get("modelName") or "unknown"
  name = str(raw).rstrip("/").split("/")[-1] or "unknown"
  return re.sub(r"(?<=\d)p(?=\d)", ".", name)


def row_local_day(raw: str) -> str:
  if not raw:
    return ""
  try:
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
      parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().date().isoformat()
  except (ValueError, OverflowError, OSError):
    return raw[:10]


def collect_fireworks(
  month_prefix: str,
  overrides: dict[str, tuple[float, float, float, float]],
) -> dict[str, Any]:
  model_costs: dict[str, float] = defaultdict(float)
  model_splits: dict[str, list[int]] = {}
  has_exact = False

  candidates = sorted(
    glob.glob(str(cache_dir() / "fireworks-usage-*.json")),
    key=lambda p: os.path.getmtime(p),
    reverse=True,
  )
  for path_str in candidates[:1]:
    data = read_json(Path(path_str))
    if not isinstance(data, dict):
      continue
    rows = data.get("serverlessCosts")
    if not isinstance(rows, list):
      continue
    for row in rows:
      if not isinstance(row, dict):
        continue
      day = row_local_day(str(row.get("startTime") or ""))
      if not day.startswith(month_prefix):
        continue
      model = fireworks_model_name(row)
      prompt = num(row.get("promptTokens"))
      cached = min(prompt, num(row.get("cachedPromptTokens")))
      uncached = num(row.get("uncachedPromptTokens"))
      if "uncachedPromptTokens" not in row:
        uncached = max(0, prompt - cached)
      out = num(row.get("completionTokens"))
      nano_usd = num(row.get("costNanoUsd"))
      if nano_usd > 0:
        has_exact = True
        cost = nano_usd / 1_000_000_000.0
      else:
        cost = token_cost("fireworks", model, uncached, out, cached, 0, overrides)
      model_costs[model] += cost
      add_split(model_splits, model, uncached, out, cached, 0)

  return build_provider_payload(
    "fireworks", "Fireworks", model_costs, model_splits, 0, not has_exact, overrides
  )


def agy_step_tokens(step: dict[str, Any]) -> tuple[int, int, int, int] | None:
  usage = step.get("usage")
  for src in ([usage] if isinstance(usage, dict) else []) + [step]:
    if "prompt_token_count" in src or "candidates_token_count" in src:
      prompt = num(src.get("prompt_token_count"))
      cached = min(prompt, num(src.get("cached_content_token_count")))
      out = num(src.get("candidates_token_count")) + num(src.get("thoughts_token_count"))
      return (max(0, prompt - cached), out, cached, 0)
    if any(k in src for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")):
      return (
        num(src.get("input_tokens")),
        num(src.get("output_tokens")),
        num(src.get("cache_read_tokens")),
        num(src.get("cache_write_tokens")),
      )
  return None


def agy_model_key(raw: str) -> str:
  text = str(raw or "").strip()
  if not text:
    return ""
  text = text.rsplit("/", 1)[-1]
  return re.sub(r"\s+", "-", text.lower()).strip("-")


def agy_step_model(step: dict[str, Any]) -> str:
  for key in ("model", "model_name", "modelName"):
    val = step.get(key)
    if isinstance(val, str) and val.strip():
      return agy_model_key(val)
  usage = step.get("usage")
  if isinstance(usage, dict):
    for key in ("model", "model_name", "modelName"):
      val = usage.get(key)
      if isinstance(val, str) and val.strip():
        return agy_model_key(val)
  return ""


def parse_agy_transcript(path: Path, month_prefix: str) -> tuple[int, dict[str, list[int]]]:
  requests = 0
  splits: dict[str, list[int]] = {}
  text = path.read_text(encoding="utf-8", errors="ignore")
  current = ""
  for line in text.splitlines():
    if not line.strip():
      continue
    try:
      step = json.loads(line)
    except ValueError:
      continue
    if not isinstance(step, dict):
      continue
    found = agy_step_model(step)
    if found:
      current = found
    tokens = agy_step_tokens(step)
    if not tokens or not any(tokens):
      continue
    day = row_local_day(str(step.get("created_at") or step.get("timestamp") or ""))
    if not day.startswith(month_prefix):
      continue
    model = current or "unknown"
    inp, out, cr, cw = tokens
    requests += 1
    add_split(splits, model, inp, out, cr, cw)
  return requests, splits


def collect_agy(
  month_prefix: str,
  month_start_ts: float,
  overrides: dict[str, tuple[float, float, float, float]],
) -> dict[str, Any]:
  root = Path(os.environ.get("AGY_DIR") or (Path.home() / ".gemini" / "antigravity-cli"))
  brain = root / "brain"
  model_costs: dict[str, float] = defaultdict(float)
  model_splits: dict[str, list[int]] = {}
  requests = 0

  if not brain.is_dir():
    return build_provider_payload(
      "agy", "Antigravity", model_costs, model_splits, 0, True, overrides
    )

  cache_path = cache_dir() / "mtd-agy-cache.json"
  raw_cache = read_json(cache_path)
  old_files: dict[str, Any] = {}
  if (
    isinstance(raw_cache, dict)
    and raw_cache.get("version") == AGY_CACHE_VERSION
    and raw_cache.get("month") == month_prefix
    and isinstance(raw_cache.get("files"), dict)
  ):
    old_files = raw_cache["files"]

  new_files: dict[str, Any] = {}
  dirty = False

  for transcript in brain.glob("*/.system_generated/logs/transcript.jsonl"):
    try:
      st = transcript.stat()
    except OSError:
      continue
    if st.st_mtime < month_start_ts:
      continue
    key = str(transcript)
    mtime_ns = st.st_mtime_ns
    size = st.st_size
    cached = old_files.get(key)
    if (
      isinstance(cached, dict)
      and cached.get("mtime_ns") == mtime_ns
      and cached.get("size") == size
      and isinstance(cached.get("models"), dict)
    ):
      entry = cached
    else:
      try:
        file_reqs, file_splits = parse_agy_transcript(transcript, month_prefix)
      except OSError:
        continue
      entry = {
        "mtime_ns": mtime_ns,
        "size": size,
        "requests": file_reqs,
        "models": file_splits,
      }
      dirty = True

    new_files[key] = entry
    requests += num(entry.get("requests"))
    for model, counts in entry["models"].items():
      if not isinstance(counts, list) or len(counts) < 4:
        continue
      inp, out, cr, cw = num(counts[0]), num(counts[1]), num(counts[2]), num(counts[3])
      model_costs[model] += token_cost("agy", model, inp, out, cr, cw, overrides)
      add_split(model_splits, model, inp, out, cr, cw)

  if dirty or len(new_files) != len(old_files):
    write_json_atomic(
      cache_path,
      {"version": AGY_CACHE_VERSION, "month": month_prefix, "files": new_files},
    )

  return build_provider_payload(
    "agy", "Antigravity", model_costs, model_splits, requests, True, overrides
  )


def agy_access_token() -> str:
  data: Any = None
  try:
    raw = subprocess.check_output(
      ["secret-tool", "lookup", "service", "gemini", "username", "antigravity"],
      text=True,
      stderr=subprocess.DEVNULL,
      timeout=3,
    )
    if raw.strip():
      data = json.loads(raw)
  except Exception:
    data = None
  if not isinstance(data, dict):
    root = Path(os.environ.get("AGY_DIR") or (Path.home() / ".gemini" / "antigravity-cli"))
    data = read_json(root / "antigravity-oauth-token")
  if not isinstance(data, dict):
    return ""
  tok = data.get("token") if isinstance(data.get("token"), dict) else {}
  return str(tok.get("access_token") or data.get("access_token") or "").strip()


def cloud_code_post(endpoint: str, token: str, body: dict[str, Any]) -> Any:
  base = (os.environ.get("CLOUD_CODE_URL") or CLOUD_CODE_URL).rstrip("/")
  if not base.startswith("https://"):
    base = CLOUD_CODE_URL
  req = urllib.request.Request(
    f"{base}/v1internal:{endpoint}",
    data=json.dumps(body).encode("utf-8"),
    headers={
      "Authorization": f"Bearer {token}",
      "Content-Type": "application/json",
      "User-Agent": "antigravity",
    },
  )
  with urllib.request.urlopen(req, timeout=6) as resp:
    raw = resp.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
      raise ValueError("response too large")
    return json.loads(raw.decode("utf-8"))


def find_agy_binary() -> str:
  found = shutil.which("agy")
  if found:
    return found
  for candidate in (
    Path.home() / ".local" / "share" / "mise" / "installs" / "antigravity-cli" / "latest" / "agy",
    Path.home() / ".local" / "share" / "mise" / "shims" / "agy",
    Path.home() / ".gemini" / "antigravity-cli" / "bin" / "agy",
  ):
    if candidate.is_file() and os.access(candidate, os.X_OK):
      return str(candidate)
  return ""


def parse_agy_usage_output(output: str) -> list[dict[str, Any]]:
  weekly: dict[str, Any] | None = None
  session: dict[str, Any] | None = None
  pattern = re.compile(
    r"^Gemini Models\s+(Weekly|Five Hour)\s+Limit Remaining\s+(\d+(?:\.\d+)?)%\s+(\S+(?:\s+\d{2}:\d{2})?)",
    re.IGNORECASE,
  )
  for line in output.splitlines():
    m = pattern.match(line.strip())
    if not m:
      continue
    kind = m.group(1).lower()
    rem_pct = float(m.group(2))
    used_frac = round(max(0.0, min(1.0, 1.0 - (rem_pct / 100.0))), 4)
    raw_ts = m.group(3).strip()
    reset_iso = ""
    try:
      if "T" in raw_ts:
        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if dt.year >= 2000:
          reset_iso = dt.isoformat()
      else:
        dt = datetime.strptime(raw_ts, "%Y-%m-%d %H:%M")
        if dt.year >= 2000:
          reset_iso = dt.astimezone().isoformat()
    except ValueError:
      reset_iso = ""
    if kind == "weekly":
      weekly = {
        "label": "Weekly (7-day)",
        "title": "Weekly",
        "percent": used_frac,
        "resetsAt": reset_iso,
      }
    else:
      session = {
        "label": "Session (5-hour)",
        "title": "Session",
        "percent": used_frac,
        "resetsAt": reset_iso,
      }
  limits: list[dict[str, Any]] = []
  if weekly:
    limits.append(weekly)
  if session:
    limits.append(session)
  return limits


def fetch_agy_limits_via_cli() -> list[dict[str, Any]]:
  agy_bin = find_agy_binary()
  if not agy_bin:
    return []
  try:
    proc = subprocess.run(
      [agy_bin, "-p", "/usage"],
      stdin=subprocess.DEVNULL,
      capture_output=True,
      text=True,
      timeout=15,
      check=False,
    )
    if proc.returncode != 0:
      return []
    return parse_agy_usage_output(proc.stdout)
  except Exception:
    return []


def fetch_agy_session_limits(force: bool) -> list[dict[str, Any]]:
  cache_path = cache_dir() / "mtd-agy-quota.json"
  now = time.time()
  cached = read_json(cache_path)
  if (
    not force
    and isinstance(cached, dict)
    and isinstance(cached.get("limits"), list)
    and (now - float(cached.get("fetchedAt", 0))) < AGY_QUOTA_TTL_SEC
  ):
    return cached["limits"]

  # Prefer `agy -p /usage` because it returns both Gemini Weekly and 5-hour limits.
  limits = fetch_agy_limits_via_cli()
  if limits:
    write_json_atomic(cache_path, {"fetchedAt": now, "limits": limits})
    return limits

  token = agy_access_token()
  if not token:
    return cached["limits"] if isinstance(cached, dict) and isinstance(cached.get("limits"), list) else []

  try:
    code = cloud_code_post(
      "loadCodeAssist",
      token,
      {"metadata": {"ideType": "ANTIGRAVITY", "platform": "PLATFORM_UNSPECIFIED", "pluginType": "GEMINI"}},
    )
    project = code.get("cloudaicompanionProject") if isinstance(code, dict) else None
    if isinstance(project, dict):
      project = project.get("id")
    body = {"project": project.strip()} if isinstance(project, str) and project.strip() else {}
    avail = cloud_code_post("fetchAvailableModels", token, body)
    models = avail.get("models") if isinstance(avail, dict) else None
    if not isinstance(models, dict):
      raise ValueError("missing models")

    chosen: dict[str, Any] | None = None
    for mid, info in models.items():
      if "gemini" not in str(mid).lower() or not isinstance(info, dict):
        continue
      qi = info.get("quotaInfo")
      if isinstance(qi, dict) and "remainingFraction" in qi:
        chosen = qi
        break

    if chosen is None:
      return cached["limits"] if isinstance(cached, dict) and isinstance(cached.get("limits"), list) else []

    rem = float(chosen["remainingFraction"])
    if not math.isfinite(rem):
      raise ValueError("non-finite remainingFraction")
    used_pct = round(max(0.0, min(1.0, 1.0 - rem)), 4)
    reset_at = str(chosen.get("resetTime") or "")
    limits = [{
      "label": "Session (5-hour)",
      "title": "Session",
      "percent": used_pct,
      "resetsAt": reset_at,
    }]
    write_json_atomic(cache_path, {"fetchedAt": now, "limits": limits})
    return limits
  except Exception:
    return cached["limits"] if isinstance(cached, dict) and isinstance(cached.get("limits"), list) else []


def _add_daily(
  daily: dict[str, dict[str, dict[str, list[int]]]],
  provider: str,
  day: str,
  model: str,
  inp: int,
  out: int,
  cr: int,
  cw: int,
) -> None:
  if not day or len(day) < 10:
    return
  day_key = day[:10]
  by_day = daily.setdefault(provider, {})
  by_model = by_day.setdefault(day_key, {})
  bucket = by_model.get(model)
  if bucket is None:
    by_model[model] = [inp, out, cr, cw]
  else:
    bucket[0] += inp
    bucket[1] += out
    bucket[2] += cr
    bucket[3] += cw


def _collect_daily_all(
  today: date,
  warnings: list[str],
) -> dict[str, dict[str, dict[str, list[int]]]]:
  cutoff_day = (today - timedelta(days=365)).isoformat()
  cutoff_ts = datetime.combine(today - timedelta(days=365), datetime.min.time()).astimezone().timestamp()
  daily: dict[str, dict[str, dict[str, list[int]]]] = {}

  # Claude
  seen_claude: dict[str, tuple[str, str, int, int, int, int]] = {}
  for path_str in sorted(glob.glob(str(cache_dir() / "claude-index-*.json"))):
    data = read_json(Path(path_str))
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
      continue
    for entry in data["files"].values():
      if not isinstance(entry, dict):
        continue
      for rec in entry.get("records") or []:
        if not isinstance(rec, list) or len(rec) < 7 or not isinstance(rec[2], str):
          continue
        day = rec[2][:10]
        if day < cutoff_day:
          continue
        rec_key = str(rec[0] or "")
        model = str(rec[1] or "unknown")
        inp, out, cr, cw = num(rec[3]), num(rec[4]), num(rec[5]), num(rec[6])
        if rec_key:
          prev = seen_claude.get(rec_key)
          if prev is not None and out < prev[3]:
            continue
          seen_claude[rec_key] = (day, model, inp, out, cr, cw)
        else:
          seen_claude[f"anon-{len(seen_claude)}"] = (day, model, inp, out, cr, cw)
  for day, model, inp, out, cr, cw in seen_claude.values():
    _add_daily(daily, "claude", day, model, inp, out, cr, cw)

  # Codex
  for path_str in sorted(glob.glob(str(cache_dir() / "codex-rollouts-*.json"))):
    data = read_json(Path(path_str))
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
      continue
    for entry in data["files"].values():
      if not isinstance(entry, dict):
        continue
      if str(entry.get("provider") or "openai") not in ("", "openai"):
        continue
      for day, models in (entry.get("days") or {}).items():
        day_s = str(day)[:10]
        if day_s < cutoff_day or not isinstance(models, dict):
          continue
        for model, counts in models.items():
          if not isinstance(counts, list) or len(counts) < 4:
            continue
          _add_daily(daily, "codex", day_s, model, num(counts[0]), num(counts[1]), num(counts[2]), num(counts[3]))

  # Fireworks
  fw_files = sorted(
    glob.glob(str(cache_dir() / "fireworks-usage-*.json")),
    key=lambda p: os.path.getmtime(p),
    reverse=True,
  )
  for path_str in fw_files[:1]:
    data = read_json(Path(path_str))
    if not isinstance(data, dict):
      continue
    for row in data.get("serverlessCosts") or []:
      if not isinstance(row, dict):
        continue
      day = row_local_day(str(row.get("startTime") or ""))
      if not day or day < cutoff_day:
        continue
      model = fireworks_model_name(row)
      prompt = num(row.get("promptTokens"))
      cached = min(prompt, num(row.get("cachedPromptTokens")))
      uncached = num(row.get("uncachedPromptTokens"))
      if "uncachedPromptTokens" not in row:
        uncached = max(0, prompt - cached)
      out = num(row.get("completionTokens"))
      _add_daily(daily, "fireworks", day, model, uncached, out, cached, 0)

  # Antigravity (per-file cached daily splits)
  root = Path(os.environ.get("AGY_DIR") or (Path.home() / ".gemini" / "antigravity-cli"))
  brain = root / "brain"
  if brain.is_dir():
    daily_cache_path = cache_dir() / "mtd-agy-daily-cache.json"
    raw_cache = read_json(daily_cache_path)
    old_files = raw_cache.get("files", {}) if isinstance(raw_cache, dict) and raw_cache.get("version") == 1 else {}
    new_files: dict[str, Any] = {}
    dirty = False
    for transcript in brain.glob("*/.system_generated/logs/transcript.jsonl"):
      try:
        st = transcript.stat()
      except OSError:
        continue
      if st.st_mtime < cutoff_ts:
        continue
      key = str(transcript)
      cached = old_files.get(key)
      if (
        isinstance(cached, dict)
        and cached.get("mtime_ns") == st.st_mtime_ns
        and cached.get("size") == st.st_size
        and isinstance(cached.get("days"), dict)
      ):
        entry = cached
      else:
        file_days: dict[str, dict[str, list[int]]] = {}
        try:
          text = transcript.read_text(encoding="utf-8", errors="ignore")
        except OSError:
          continue
        current = ""
        for line in text.splitlines():
          if not line.strip():
            continue
          try:
            step = json.loads(line)
          except ValueError:
            continue
          if not isinstance(step, dict):
            continue
          found = agy_step_model(step)
          if found:
            current = found
          tokens = agy_step_tokens(step)
          if not tokens or not any(tokens):
            continue
          day = row_local_day(str(step.get("created_at") or step.get("timestamp") or ""))
          if not day or day < cutoff_day:
            continue
          by_m = file_days.setdefault(day, {})
          m_name = current or "unknown"
          b = by_m.get(m_name)
          if b is None:
            by_m[m_name] = [tokens[0], tokens[1], tokens[2], tokens[3]]
          else:
            b[0] += tokens[0]
            b[1] += tokens[1]
            b[2] += tokens[2]
            b[3] += tokens[3]
        entry = {"mtime_ns": st.st_mtime_ns, "size": st.st_size, "days": file_days}
        dirty = True
      new_files[key] = entry
      for day, models in entry["days"].items():
        if day < cutoff_day or not isinstance(models, dict):
          continue
        for m_name, c in models.items():
          if isinstance(c, list) and len(c) >= 4:
            _add_daily(daily, "agy", day, m_name, num(c[0]), num(c[1]), num(c[2]), num(c[3]))
    if dirty or len(new_files) != len(old_files):
      write_json_atomic(daily_cache_path, {"version": 1, "files": new_files})

  return daily


PROVIDER_NAMES = {
  "claude": "Claude Code",
  "codex": "Codex",
  "agy": "Antigravity",
  "fireworks": "Fireworks",
}


def build_window(
  daily: dict[str, dict[str, dict[str, list[int]]]],
  start_day: date,
  end_day: date,
  overrides: dict[str, tuple[float, float, float, float]],
) -> dict[str, Any]:
  start_iso = start_day.isoformat()
  end_iso = end_day.isoformat()
  span = (end_day - start_day).days

  prov_totals: dict[str, list[int]] = {}
  prov_costs: dict[str, float] = defaultdict(float)
  model_rows: list[dict[str, Any]] = []
  day_provider_tokens: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

  for prov, by_day in daily.items():
    p_inp = p_out = p_cr = p_cw = 0
    m_splits: dict[str, list[int]] = {}
    for day, models in by_day.items():
      if day < start_iso or day > end_iso:
        continue
      day_tok = 0
      for model, c in models.items():
        inp, out, cr, cw = c[0], c[1], c[2], c[3]
        p_inp += inp
        p_out += out
        p_cr += cr
        p_cw += cw
        day_tok += inp + out + cw
        add_split(m_splits, model, inp, out, cr, cw)
      if day_tok > 0:
        day_provider_tokens[day][prov] += day_tok
    if p_inp + p_out + p_cr + p_cw <= 0:
      continue
    prov_totals[prov] = [p_inp, p_out, p_cr, p_cw]
    for model, s in m_splits.items():
      cost = token_cost(prov, model, s[0], s[1], s[2], s[3], overrides)
      prov_costs[prov] += cost
      model_rows.append({
        "name": model,
        "provider": prov,
        "tokens": s[0] + s[1] + s[3],
        "totalTokens": s[0] + s[1] + s[2] + s[3],
        "costUsd": round(cost, 2),
      })

  breakdown = {
    "input": sum(v[0] for v in prov_totals.values()),
    "output": sum(v[1] for v in prov_totals.values()),
    "cacheRead": sum(v[2] for v in prov_totals.values()),
    "cacheWrite": sum(v[3] for v in prov_totals.values()),
  }
  denom = breakdown["input"] + breakdown["cacheRead"] + breakdown["cacheWrite"]
  providers_list = []
  for prov, v in prov_totals.items():
    p_denom = v[0] + v[2] + v[3]
    providers_list.append({
      "id": prov,
      "name": PROVIDER_NAMES.get(prov, prov),
      "tokens": v[0] + v[1] + v[3],
      "output": v[1],
      "costUsd": round(prov_costs[prov], 2),
      "cacheHit": (v[2] / p_denom) if p_denom > 0 else 0.0,
      "breakdown": {"input": v[0], "output": v[1], "cacheRead": v[2], "cacheWrite": v[3]},
    })
  providers_list.sort(key=lambda item: (-item["costUsd"], -item["tokens"], item["id"]))
  model_rows.sort(key=lambda item: (-item["costUsd"], -item["tokens"], item["name"]))

  active_ids = sorted(prov_totals.keys())
  days_list: list[dict[str, Any]] = []
  if span > 0:
    if span > 31:
      count = (span + 1) // 7
      first = end_day - timedelta(days=count * 7 - 1)
      buckets = {(first + timedelta(days=i * 7)).isoformat(): dict.fromkeys(active_ids, 0) for i in range(count)}
      for day_iso, pmap in day_provider_tokens.items():
        d = date.fromisoformat(day_iso)
        if d < first or d > end_day:
          continue
        b_iso = (first + timedelta(days=((d - first).days // 7) * 7)).isoformat()
        if b_iso in buckets:
          for pid, tok in pmap.items():
            buckets[b_iso][pid] = buckets[b_iso].get(pid, 0) + tok
      days_list = [{"date": k, "providers": buckets[k]} for k in sorted(buckets)]
    else:
      buckets = {(start_day + timedelta(days=i)).isoformat(): dict.fromkeys(active_ids, 0) for i in range(span + 1)}
      for day_iso, pmap in day_provider_tokens.items():
        if day_iso in buckets:
          for pid, tok in pmap.items():
            buckets[day_iso][pid] = buckets[day_iso].get(pid, 0) + tok
      days_list = [{"date": k, "providers": buckets[k]} for k in sorted(buckets)]

  return {
    "tokens": breakdown["input"] + breakdown["output"] + breakdown["cacheWrite"],
    "output": breakdown["output"],
    "costUsd": round(sum(prov_costs.values()), 2),
    "cacheHit": (breakdown["cacheRead"] / denom) if denom > 0 else 0.0,
    "breakdown": breakdown,
    "providers": providers_list,
    "models": model_rows,
    "days": days_list,
  }


def build_windows(today: date, overrides: dict[str, tuple[float, float, float, float]], warnings: list[str]) -> dict[str, Any]:
  daily = _collect_daily_all(today, warnings)
  specs = [
    ("today", today),
    ("mtd", today.replace(day=1)),
    ("7d", today - timedelta(days=6)),
    ("30d", today - timedelta(days=29)),
    ("6m", today - timedelta(days=182)),
    ("1y", today - timedelta(days=364)),
  ]
  return {name: build_window(daily, start, today, overrides) for name, start in specs}


def main() -> None:
  parser = argparse.ArgumentParser(add_help=False)
  parser.add_argument("--force", action="store_true")
  parser.add_argument("--windows", action="store_true")
  args, _ = parser.parse_known_args()

  today = date.today()
  overrides = load_pricing_overrides()
  warnings: list[str] = []

  if args.windows:
    payload = {
      "updatedAtMs": int(time.time() * 1000),
      "windows": build_windows(today, overrides, warnings),
      "warnings": warnings,
    }
    json.dump(payload, sys.stdout)
    sys.stdout.write("\n")
    return

  month_prefix = today.strftime("%Y-%m")
  month_start = datetime(today.year, today.month, 1).astimezone().timestamp()

  agy_payload = collect_agy(month_prefix, month_start, overrides)
  agy_limits = fetch_agy_session_limits(args.force)
  if agy_limits:
    agy_payload["limits"] = agy_limits

  providers = {
    "claude": collect_claude(month_prefix, overrides, warnings),
    "codex": collect_codex(month_prefix, overrides, warnings),
    "agy": agy_payload,
    "fireworks": collect_fireworks(month_prefix, overrides),
  }

  total_cost = round(sum(p["costUsd"] for p in providers.values()), 2)
  payload = {
    "month": month_prefix,
    "updatedAtMs": int(time.time() * 1000),
    "totalCostUsd": total_cost,
    "providers": providers,
    "warnings": warnings,
  }
  json.dump(payload, sys.stdout)
  sys.stdout.write("\n")


if __name__ == "__main__":
  main()
