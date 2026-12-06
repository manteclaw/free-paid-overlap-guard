# free-paid-overlap-guard

A source-level checker for anyone who runs **both** a free MCP server and a
paid HTTP API (for example an x402-paywalled service) over the same data:
the free tools must never give away what the paid endpoints sell.

The script extracts both sets from source — the free side's `@mcp.tool()`
functions and the paid side's `endpoint(...)` route registrations — and
flags overlaps for review before you list or ship anything new.

## What it flags

**EXACT COLLISION** — a free tool whose name is identical to a paid handler
function name or route slug (with `-` normalised to `_`). These are
near-certain overlaps. Any collision makes the script exit `1`.

**CANDIDATE** — a pair that shares a real signal but not a name:

- two or more shared distinctive name tokens (tool name vs route path /
  slug), or
- a shared name token backed by the same upstream data source, or
- the same upstream data source plus shared topic tokens (from
  docstrings / route descriptions).

Upstream sources are recognised from f-string templates such as
`{DEXSCREENER}/token-boosts/top/v1`, plain URLs, and a few RPC / contract
markers (e.g. Chainlink `latestRoundData`). Candidates are printed with a
score and the reasons they were flagged; raise or lower the bar with
`--min-score`.

## Why a candidate still needs a human pass

The checker compares names and data sources. It cannot see what a caller
actually gets back, or at what fidelity — and that is what decides an
overlap:

- A free tool returning a **subset of a paid payload at full fidelity** is
  an overlap, even if the subset is small.
- A free tool returning only a **degraded teaser** — rounded, coarsened,
  banded or masked values — is fine. The script notes when the free side
  visibly uses degradation helpers (`_coarse`, `_band(`, `_whole_pct`,
  `_mask_addr`, `_fmt_pct`); a candidate whose free side is *not* degraded
  is flagged `[free side NOT degraded]` and deserves the closest look.

Worked example: a free tool `token_info` returning a token's full name,
symbol and decimals while a paid `/token/info` endpoint sells the same
payload is an overlap. The same tool returning only a rounded teaser value
is a candidate for human review, not a collision.

## Usage

```sh
python3 free-paid-overlap-guard.py [--mcp PATH] [--base PATH]
                                   [--solana PATH]
                                   [--min-score FLOAT] [--quiet]
```

Defaults are relative to the current directory:

| Flag          | Default                | Notes                                   |
| ------------- | ---------------------- | --------------------------------------- |
| `--mcp`       | `./mcp-server.py`      | Required input; missing file = exit 2.  |
| `--base`      | `./paid-server-base.py`   | Optional; skipped if missing.        |
| `--solana`    | `./paid-server-solana.py` | Optional; skipped if missing.        |
| `--min-score` | `0.5`                  | Minimum candidate score to print.       |
| `--quiet`     | off                    | Print collisions and counts only.       |

Example:

```sh
python3 free-paid-overlap-guard.py \
    --mcp ./my-mcp-server.py \
    --base ./my-paid-server.py
```

## Exit codes

| Code | Meaning                                        |
| ---- | ---------------------------------------------- |
| `0`  | No exact-name collisions.                      |
| `1`  | At least one exact-name collision found.       |
| `2`  | The `--mcp` input file does not exist.         |

## Limits

This is a flagging tool, not a judge. It works on name and upstream
heuristics only: it does not execute either server, diff response payloads,
or understand semantics. A clean run does not prove there is no overlap,
and a candidate is not proof that there is one — the human semantic pass
(what does a caller actually get back, at what fidelity?) is the decision.

## Tests

```sh
python3 test_free_paid_overlap_guard.py
```

## License

MIT — see `LICENSE`.
