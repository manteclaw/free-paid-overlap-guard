#!/usr/bin/env python3
"""Tests for free-paid-overlap-guard.py.

Run with:  python3 test_free_paid_overlap_guard.py
Exits 0 when every test passes, 1 otherwise.
"""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "free-paid-overlap-guard.py"

spec = importlib.util.spec_from_file_location("overlap_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


MCP_FIXTURE = '''
from mcp.server import FastMCP

mcp = FastMCP("fixture")


@mcp.tool()
async def token_info(address: str):
    """Get full token info: name, symbol and decimals."""
    url = f"{DEXSCREENER}/tokens/v1/{address}"
    return await fetch(url)


@mcp.tool()
async def boost_leaders():
    """Leaderboard of top token boosts ranking."""
    url = f"{DEXSCREENER}/token-boosts/top/v1"
    return _coarse(await fetch(url))
'''

PAID_FIXTURE = '''
@endpoint("/token/info", "0.10", "Token info lookup", "token-info")
async def token_info(address: str):
    url = f"{DEXSCREENER}/tokens/v1/{address}"
    return await fetch(url)


@endpoint("/boosts/top", "0.05", "Top token boosts ranking data", "top-boosts")
async def top_boosts():
    url = f"{DEXSCREENER}/token-boosts/top/v1"
    return await fetch(url)
'''

MCP_CLEAN_FIXTURE = '''
from mcp.server import FastMCP

mcp = FastMCP("fixture")


@mcp.tool()
async def chain_summary():
    """Summarise chain activity."""
    url = f"{DEFILLAMA}/v2/chains"
    return await fetch(url)
'''


def write_fixture(tmpdir, name, source):
    path = Path(tmpdir) / name
    path.write_text(source)
    return str(path)


class TestTokens(unittest.TestCase):
    def test_basic_split_and_lowercase(self):
        self.assertEqual(guard.tokens("Token-Info Lookup"),
                         {"token", "info", "lookup"})

    def test_stop_tokens_and_short_words_dropped(self):
        self.assertEqual(guard.tokens("v2 api the a price of x"), {"price"})

    def test_underscores_and_digits(self):
        self.assertEqual(guard.tokens("top_gainers_24h"),
                         {"top", "gainers", "24h"})


class TestUpstreamHints(unittest.TestCase):
    def test_fstring_template(self):
        code = 'url = f"{DEXSCREENER}/token-boosts/top/v1"'
        self.assertIn("token-boosts/top/v1", guard.upstream_hints(code))

    def test_plain_url(self):
        code = 'url = "https://api.coingecko.com/api/v3/coins/markets"'
        self.assertIn("api/v3/coins/markets", guard.upstream_hints(code))

    def test_rpc_marker(self):
        self.assertIn("chainlink:latestRoundData",
                      guard.upstream_hints("call latestRoundData() now"))

    def test_no_hints(self):
        self.assertEqual(guard.upstream_hints("return 42"), set())


class TestDegraded(unittest.TestCase):
    def test_coarse_helper_counts_as_degraded(self):
        self.assertTrue(guard.degraded("return _coarse(value)"))

    def test_mask_helper_counts_as_degraded(self):
        self.assertTrue(guard.degraded("return _mask_addr(addr)"))

    def test_plain_code_not_degraded(self):
        self.assertFalse(guard.degraded("return value"))


class TestExtractMcpTools(unittest.TestCase):
    def test_extracts_both_tools(self):
        with tempfile.TemporaryDirectory() as td:
            path = write_fixture(td, "mcp-server.py", MCP_FIXTURE)
            tools = guard.extract_mcp_tools(path)
        self.assertEqual([t["name"] for t in tools],
                         ["token_info", "boost_leaders"])

    def test_tool_fields(self):
        with tempfile.TemporaryDirectory() as td:
            path = write_fixture(td, "mcp-server.py", MCP_FIXTURE)
            tools = {t["name"]: t for t in guard.extract_mcp_tools(path)}
        self.assertIn("token-boosts/top/v1", tools["boost_leaders"]["upstreams"])
        self.assertTrue(tools["boost_leaders"]["degraded"])
        self.assertFalse(tools["token_info"]["degraded"])
        self.assertIn("token", tools["token_info"]["name_tokens"])


class TestExtractPaidRoutes(unittest.TestCase):
    def test_extracts_both_routes(self):
        with tempfile.TemporaryDirectory() as td:
            path = write_fixture(td, "paid.py", PAID_FIXTURE)
            routes = guard.extract_paid_routes(path)
        self.assertEqual([r["path"] for r in routes],
                         ["/token/info", "/boosts/top"])

    def test_route_fields(self):
        with tempfile.TemporaryDirectory() as td:
            path = write_fixture(td, "paid.py", PAID_FIXTURE)
            routes = {r["path"]: r for r in guard.extract_paid_routes(path)}
        info = routes["/token/info"]
        self.assertEqual(info["price"], "0.10")
        self.assertEqual(info["slug"], "token-info")
        self.assertEqual(info["handler"], "token_info")
        self.assertIn("token-boosts/top/v1",
                      routes["/boosts/top"]["upstreams"])


def make_tool(name, name_tokens, tokens_, upstreams, degraded_=False):
    return {"name": name, "args": "", "doc": "",
            "name_tokens": set(name_tokens), "tokens": set(tokens_),
            "upstreams": set(upstreams), "degraded": degraded_}


def make_route(path, handler, slug, name_tokens, tokens_, upstreams):
    return {"path": path, "price": "0.10", "description": "", "slug": slug,
            "handler": handler, "name_tokens": set(name_tokens),
            "tokens": set(tokens_), "upstreams": set(upstreams)}


class TestCompare(unittest.TestCase):
    def test_exact_name_collision(self):
        tool = make_tool("token_info", {"token", "info"},
                         {"token", "info"}, set())
        route = make_route("/token/info", "token_info", "token-info",
                           {"token", "info"}, {"token", "info"}, set())
        collisions, candidates = guard.compare([tool], [route], "Base", 0.5)
        self.assertEqual(len(collisions), 1)
        self.assertEqual(candidates, [])

    def test_slug_collision(self):
        tool = make_tool("token_info", {"token", "info"},
                         {"token", "info"}, set())
        route = make_route("/lookup", "lookup_handler", "token-info",
                           {"lookup"}, {"lookup"}, set())
        collisions, _ = guard.compare([tool], [route], "Base", 0.5)
        self.assertEqual(len(collisions), 1)

    def test_shared_upstream_candidate(self):
        tool = make_tool("boost_leaders", {"boost", "leaders"},
                         {"boost", "leaders", "leaderboard", "top",
                          "token", "boosts", "ranking"},
                         {"token-boosts/top/v1"})
        route = make_route("/boosts/top", "top_boosts", "top-boosts",
                           {"boosts", "top"},
                           {"boosts", "top", "token", "ranking", "data"},
                           {"token-boosts/top/v1"})
        collisions, candidates = guard.compare([tool], [route], "Base", 0.5)
        self.assertEqual(collisions, [])
        self.assertEqual(len(candidates), 1)
        score, c_tool, c_route, reasons = candidates[0]
        self.assertEqual(c_tool["name"], "boost_leaders")
        self.assertEqual(c_route["path"], "/boosts/top")
        self.assertGreaterEqual(score, 0.5)
        self.assertTrue(any("shared upstream" in r for r in reasons))

    def test_unrelated_pair_is_quiet(self):
        tool = make_tool("chain_summary", {"chain", "summary"},
                         {"chain", "summary"}, {"v2/chains"})
        route = make_route("/token/info", "token_info", "token-info",
                           {"token", "info"}, {"token", "info"},
                           {"tokens/v1"})
        collisions, candidates = guard.compare([tool], [route], "Base", 0.5)
        self.assertEqual(collisions, [])
        self.assertEqual(candidates, [])


class TestCliEndToEnd(unittest.TestCase):
    def run_cli(self, *argv):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *argv],
            capture_output=True, text=True, timeout=60)

    def test_exit_1_on_collision(self):
        with tempfile.TemporaryDirectory() as td:
            mcp = write_fixture(td, "mcp-server.py", MCP_FIXTURE)
            paid = write_fixture(td, "paid-server-base.py", PAID_FIXTURE)
            result = self.run_cli("--mcp", mcp, "--base", paid,
                                  "--solana", str(Path(td) / "absent.py"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("COLLISION", result.stdout)

    def test_exit_0_without_collision(self):
        with tempfile.TemporaryDirectory() as td:
            mcp = write_fixture(td, "mcp-server.py", MCP_CLEAN_FIXTURE)
            paid = write_fixture(td, "paid-server-base.py", PAID_FIXTURE)
            result = self.run_cli("--mcp", mcp, "--base", paid,
                                  "--solana", str(Path(td) / "absent.py"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK:", result.stdout)

    def test_exit_2_on_missing_mcp(self):
        with tempfile.TemporaryDirectory() as td:
            missing = str(Path(td) / "no-such-mcp.py")
            result = self.run_cli("--mcp", missing)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("not found", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
