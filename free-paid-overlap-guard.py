#!/usr/bin/env python3
"""Free/paid overlap guard.

If you run both a free MCP server and a paid HTTP API (for example an
x402-paywalled service) over the same data, the free tools must never
give away what the paid endpoints sell. This script checks that from
source, before you list or ship anything new.

It extracts both sets from source and prints candidate overlaps for
human semantic review:

  * EXACT-NAME COLLISIONS -- a free tool whose name is identical to a
    paid handler function name or route slug. These are near-certain
    overlaps and make the script exit 1.
  * CANDIDATES -- pairs sharing distinctive name tokens (tool name vs
    route path / slug / description) and/or the same upstream data
    source (same API path fragment in both bodies, e.g. DexScreener
    "token-boosts/top", DeFiLlama "v2/chains", CoinGecko
    "coins/markets").

It is a flagging tool, not a judge: a candidate still needs the
semantic check -- what does a caller actually get back, at what
fidelity? A free tool that returns a subset of a paid payload at full
fidelity is an overlap; a free tool that returns only a degraded
teaser is not.

Worked example: a free tool `token_info` returning a token's full
name, symbol and decimals while a paid `/token/info` endpoint sells
the same payload is an overlap. The same tool returning only a
rounded teaser value is a candidate for human review, not a
collision.

Usage:
    python3 free-paid-overlap-guard.py [--mcp PATH] [--base PATH]
                                       [--solana PATH]
                                       [--min-score FLOAT] [--quiet]

The --base/--solana files are optional: a missing paid-server file is
skipped. A missing --mcp file is an error (exit 2).

Exit codes: 0 = no exact-name collisions, 1 = exact-name collision(s)
found, 2 = missing MCP input file.
"""

import argparse
import re
import sys
from pathlib import Path

DEFAULT_MCP = Path("mcp-server.py")
DEFAULT_BASE = Path("paid-server-base.py")
DEFAULT_SOLANA = Path("paid-server-solana.py")

STOP_TOKENS = {"v1", "v2", "api", "the", "a", "an", "of", "for", "on", "in",
               "by", "per", "call", "usdc", "usd"}
# Chain names appear in names on both sides without implying the same
# function, so they never drive the name-similarity score on their own.
CHAIN_TOKENS = {"base", "solana"}


def tokens(text):
    """Distinctive word tokens from a name / path / slug / description."""
    words = re.split(r"[^a-z0-9]+", text.lower())
    return {w for w in words if len(w) > 1 and w not in STOP_TOKENS}


def upstream_hints(code):
    """Upstream API path fragments referenced in a code segment.

    Catches f-string templates like {DEXSCREENER}/token-boosts/top/v1 and
    plain URLs; normalised to the path after the host/constant so the same
    dataset lines up across codebases.
    """
    hints = set()
    for m in re.finditer(r"\{[A-Z_]+\}/([a-z0-9\-_/]+)", code):
        hints.add(m.group(1).rstrip("/"))
    for m in re.finditer(r"https?://[a-z0-9.\-]+/([a-z0-9\-_/]+)", code):
        hints.add(m.group(1).rstrip("/"))
    # RPC / contract markers that identify a data source without a URL.
    for marker, label in (("latestRoundData", "chainlink:latestRoundData"),
                          ("eth_getStorageAt", "rpc:eth_getStorageAt"),
                          ("feeHistory", "rpc:feeHistory"),
                          ("getBlock", "rpc:getBlock")):
        if marker in code:
            hints.add(label)
    return hints


def degraded(code):
    """True if the segment visibly degrades output (lite-teaser helpers)."""
    return any(h in code for h in ("_coarse", "_band(", "_whole_pct",
                                   "_mask_addr", "_fmt_pct"))


# ---------------------------------------------------------------- MCP side

def extract_mcp_tools(path):
    src = Path(path).read_text()
    tools = []
    parts = re.split(r"@mcp\.tool\(\)\s*\n", src)
    for part in parts[1:]:
        m = re.match(r"async def (\w+)\(([^)]*)\)", part)
        if not m:
            continue
        body = re.split(r"\n(?=@mcp\.tool|@app\.|if __name__)", part)[0]
        doc = ""
        dm = re.search(r'"""(.*?)"""', body, re.S)
        if dm:
            doc = " ".join(dm.group(1).split())
        tools.append({
            "name": m.group(1),
            "args": m.group(2),
            "doc": doc,
            "tokens": tokens(m.group(1)) | tokens(doc),
            "name_tokens": tokens(m.group(1)),
            "upstreams": upstream_hints(body),
            "degraded": degraded(body),
        })
    return tools


# --------------------------------------------------------------- paid side

def _balanced_span(src, start):
    """Return the (start, end) span of the parenthesised call at `start`."""
    i = src.index("(", start)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "(":
            depth += 1
        elif src[j] == ")":
            depth -= 1
            if depth == 0:
                return i, j + 1
    return i, len(src)


def extract_paid_routes(path):
    src = Path(path).read_text()
    routes = []
    starts = [m.start() for m in re.finditer(r"(?m)^\s*@?endpoint\(", src)]
    for idx, start in enumerate(starts):
        end = starts[idx + 1] if idx + 1 < len(starts) else len(src)
        seg = src[start:end]
        _, call_end = _balanced_span(src, start)
        call = src[start:call_end]
        strings = re.findall(r'"([^"]*)"', call)
        if len(strings) < 2 or not strings[0].startswith("/"):
            continue
        route_path, price = strings[0], strings[1]
        description = strings[2] if len(strings) > 2 else ""
        slug = strings[-1] if len(strings) > 3 else ""
        handler = ""
        hm = re.search(r"async def (\w+)\(", seg[call_end - start:])
        if hm:
            handler = hm.group(1)
        else:
            dm = re.search(r"\)\s*\(\s*(\w+)\s*\)", seg[call_end - start:])
            if dm:
                handler = dm.group(1)
        body = seg[:6000]
        routes.append({
            "path": route_path,
            "price": price,
            "description": description,
            "slug": slug,
            "handler": handler,
            "tokens": tokens(route_path) | tokens(slug) | tokens(description),
            "name_tokens": tokens(route_path) | tokens(slug),
            "upstreams": upstream_hints(body),
        })
    return routes


# ---------------------------------------------------------------- compare

def compare(tools, routes, server_label, min_score):
    collisions, candidates = [], []
    for tool in tools:
        for route in routes:
            reasons = []
            score = 0.0
            if tool["name"] == route["handler"] or \
                    tool["name"] == route["slug"].replace("-", "_"):
                collisions.append((tool, route))
                continue
            shared = (tool["name_tokens"] & route["name_tokens"]) - CHAIN_TOKENS
            containment = 0.0
            if shared:
                containment = len(shared) / max(
                    1, min(len(tool["name_tokens"] - CHAIN_TOKENS),
                           len(route["name_tokens"] - CHAIN_TOKENS)))
                score += containment
                reasons.append(f"shared name tokens: {sorted(shared)}")
            shared_doc = (tool["tokens"] & route["tokens"]) - shared
            topic_bonus = 0.25 if len(shared_doc) >= 2 else 0.0
            if topic_bonus:
                reasons.append(f"shared topic tokens: {sorted(shared_doc)[:5]}")
            shared_up = tool["upstreams"] & route["upstreams"]
            if shared_up:
                score += 0.6
                reasons.append(f"shared upstream: {sorted(shared_up)}")
            # A pair is a candidate only on a real signal: two or more
            # shared name tokens, or a shared name token backed by the
            # same upstream dataset, or the same upstream plus topic
            # overlap. One generic shared word ("block", "price") or
            # topic words alone are too weak to flag.
            qualifies = (len(shared) >= 2 or
                         (shared and shared_up) or
                         (shared_up and topic_bonus))
            if qualifies and score + topic_bonus >= min_score:
                candidates.append((score + topic_bonus, tool, route, reasons))
    candidates.sort(key=lambda c: -c[0])
    return collisions, candidates


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mcp", default=str(DEFAULT_MCP))
    ap.add_argument("--base", default=str(DEFAULT_BASE))
    ap.add_argument("--solana", default=str(DEFAULT_SOLANA))
    ap.add_argument("--min-score", type=float, default=0.5,
                    help="minimum candidate score to print (default 0.5)")
    ap.add_argument("--quiet", action="store_true",
                    help="print collisions and counts only")
    args = ap.parse_args()

    if not Path(args.mcp).exists():
        print(f"error: MCP server file not found: {args.mcp}",
              file=sys.stderr)
        return 2

    tools = extract_mcp_tools(args.mcp)
    servers = []
    if Path(args.base).exists():
        servers.append(("Base", extract_paid_routes(args.base)))
    if Path(args.solana).exists():
        servers.append(("Solana", extract_paid_routes(args.solana)))

    total_routes = sum(len(r) for _, r in servers)
    print(f"MCP tools: {len(tools)}   paid routes: {total_routes} "
          f"({', '.join(f'{label} {len(r)}' for label, r in servers)})")
    print()

    n_collisions = 0
    for label, routes in servers:
        collisions, candidates = compare(tools, routes, label, args.min_score)
        n_collisions += len(collisions)
        print(f"== {label}: {len(collisions)} exact-name collisions, "
              f"{len(candidates)} candidates ==")
        for tool, route in sorted(collisions, key=lambda c: c[0]["name"]):
            print(f"  COLLISION  {tool['name']:<24} == {route['path']} "
                  f"({route['price']})")
        if not args.quiet:
            for score, tool, route, reasons in candidates:
                flag = "" if tool["degraded"] else "  [free side NOT degraded]"
                print(f"  candidate  {tool['name']:<24} ~~ {route['path']} "
                      f"({route['price']})  score={score:.2f}{flag}")
                for r in reasons:
                    print(f"             - {r}")
        print()

    if n_collisions:
        print(f"FAIL: {n_collisions} exact-name collision(s) — a free tool "
              f"shares its name with a paid handler/slug. Review before "
              f"listing anything new.")
        return 1
    print("OK: no exact-name collisions. Candidates above still need a "
          "semantic pass (subset at full fidelity = overlap).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
