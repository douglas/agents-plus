# Agents+

An [Omarchy](https://omarchy.org) bar widget that extends the built-in `omarchy.agents` panel with month-to-date (MTD) spend estimates, per-model breakdowns, hover token tooltips, and color-coded remaining quota bars.

![Agents+ preview](preview.png)

## Features

- **MTD spend summary:** Pinned grand total in the panel header, plus per-provider MTD totals and request counts sorted by spend.
- **Per-model breakdown:** Top models per provider with estimated USD spend, a clickable `+N more models` toggle, and hover tooltips showing input/output/cache token splits and applied $/1M rates.
- **Color-coded remaining quota bars:** Draining bars (green > 40%, amber 20–40%, urgent < 20%, theme-aware on light and dark surfaces) with remaining percentages and `Refreshes in ...` countdowns — including both **Weekly** and **Five Hour** limits for Antigravity (`agy`) and **Spend limit** for Codex.
- **Multi-window Usage tab:** Switch between **Overview** and **Usage** (`Today`, `MTD`, `7D`, `30D`, `6M`, `1Y`) for provider-filtered stacked bar charts, cache-hit rates, model totals, and input/cache/output token breakdowns — computed lazily on tab open with zero background SQLite scanning.
- **Zero LLM tokens:** Reads Omarchy's incremental local caches (`~/.cache/omarchy/agent-usage/`) and local Antigravity transcripts; never prompts any model.

## Install

```sh
omarchy plugin add https://github.com/douglas/agents-plus.git --enable
```

If you had the stock Agents widget enabled, you can disable it so you don't see two robot icons:

```sh
omarchy plugin disable omarchy.agents
```

## Usage

| Input | Does |
| --- | --- |
| Left click | Open or close the panel |
| Right click | Launch your default coding agent |
| Middle click / `r` / Refresh button | Force-refresh usage, quotas, and MTD spend |
| Click `+N more models` | Expand or collapse the full model list for that provider |
| Hover a model row | Show input / output / cache token counts and $/1M rates |
| Drag a provider icon / `Ctrl+Up`/`Down` | Reorder providers |
| Escape | Close the panel |

From a script or keybinding:

```sh
omarchy-shell shell summon io.github.douglas.agents-plus '{}'
omarchy-shell shell hide io.github.douglas.agents-plus
```

## Custom model pricing

Estimated costs use built-in per-1M-token list prices. Override any model (exact name or lowercase substring) in `~/.config/omarchy/agents/pricing.json`:

```json
{
  "claude-opus-5-5": {
    "input": 5.0,
    "output": 25.0,
    "cacheRead": 0.5,
    "cacheWrite": 6.25
  },
  "gpt-6.1-sol": {
    "input": 2.5,
    "output": 15.0,
    "cacheRead": 0.25,
    "cacheWrite": 0.0
  }
}
```

## Configure

Move it in the bar:

```sh
omarchy bar move io.github.douglas.agents-plus --section centerEnd
```

Change settings:

```sh
omarchy bar set io.github.douglas.agents-plus maxModelsPerProvider 8
omarchy bar set io.github.douglas.agents-plus refreshIntervalSec 600
```

| Key | Default | Meaning |
| --- | --- | --- |
| `refreshIntervalSec` | `900` | Background refresh interval in seconds (`30`–`3600`) |
| `maxModelsPerProvider` | `6` | Models shown per provider before the `+N more models` toggle |
| `syncMode` | `Off` | Merge local usage snapshots across devices (`Off` / `On`) |
| `syncDir` | `""` | Synced folder path when `syncMode` is `On` |

## Remove

```sh
omarchy plugin remove io.github.douglas.agents-plus
```

## Network access and privileges

Agents+ runs inside the Omarchy shell with your user's permissions.

- **Local files read:** Omarchy's usage records (`~/.local/state/omarchy/agents/usage/*.json`), Omarchy's incremental caches (`~/.cache/omarchy/agent-usage/`), current-month Antigravity transcripts (`~/.gemini/antigravity-cli/brain/`), and optional pricing overrides (`~/.config/omarchy/agents/pricing.json`).
- **Subprocesses run:**
  - `omarchy-agent-usage-update` (Omarchy's own collector orchestrator) on the refresh timer and on demand.
  - `mtd_spend.py` (bundled Python script, 15-second cooldown on panel open) to aggregate MTD spend and cache Antigravity's quota.
  - `agy -p /usage` (at most once every 5 minutes, cached in `~/.cache/omarchy/agent-usage/mtd-agy-quota.json`) to read Antigravity's Weekly and Five Hour quota bars without spending LLM tokens. If `agy` is unavailable, falls back to Google's fixed HTTPS Cloud Code API (`https://daily-cloudcode-pa.googleapis.com/v1internal:fetchAvailableModels`) using `agy`'s read-only OAuth token.
- **UI safety:** Every dynamic text element uses `Text.PlainText` so untrusted model names or API strings are never interpreted as rich text.

## Development

Run the test suite and manifest validator:

```sh
test/run
omarchy plugin validate .
```

Lint QML with `qs.*` mapped to Omarchy's shell:

```sh
mkdir -p /tmp/agents-plus-lint && ln -sfn "$OMARCHY_PATH/shell" /tmp/agents-plus-lint/qs
/usr/lib/qt6/bin/qmllint -I /tmp/agents-plus-lint Panel.qml Main.qml Agent.qml UsageTab.qml
```

## Credits

- Built on Omarchy's built-in [`omarchy.agents`](https://github.com/basecamp/omarchy) widget (MIT).
- The multi-window **Usage** tab design is inspired by Nejc's [`omarchy-ai-usage`](https://github.com/nejcm/omarchy-ai-usage) plugin (MIT).
