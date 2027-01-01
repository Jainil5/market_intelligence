import asyncio
import json
import os
import sys

from mcp import Client, StdioServerParameters

from connector import main as connector
from engine import config, database


def session(server, work):
    async def go():
        async with Client(server) as client:
            return await work(client)
    return asyncio.run(go())


def names(server):
    async def work(client):
        return {t.name: t for t in (await client.list_tools()).tools}
    return session(server, work)


def call(server, name, **arguments):
    async def work(client):
        result = await client.call_tool(name, arguments)
        text = result.content[0].text
        return result.is_error, text if result.is_error else json.loads(text)
    return session(server, work)


def test_portfolio_is_shared_only_if_asked(monkeypatch):
    tools = names(connector.build())
    assert "get_portfolio" not in tools and len(tools) == len(connector.TOOLS)
    assert all(t.annotations.read_only_hint and t.description for t in tools.values())
    assert call(connector.build(), "get_portfolio")[0]
    monkeypatch.setenv("MI_MCP_PORTFOLIO", "1")
    assert "get_portfolio" in names(connector.build())


def test_errors_are_readable():
    failed, text = call(connector.build(), "get_quote", symbol="NOPE")
    assert failed and "Unknown symbol 'NOPE'" in text


def test_over_a_real_connection(tmp_path):
    """Start it the way Claude does, and use every tool."""
    server = StdioServerParameters(command=sys.executable, args=["-m", "connector.main"], cwd=tmp_path, env={
        **os.environ, "MI_MODE": "demo", "MI_DATA_DIR": str(tmp_path), "MI_MCP_PORTFOLIO": "1",
        "PYTHONPATH": str(config.ROOT)})
    calls = [("search_instruments", {"query": "reliance"}), ("get_quote", {"symbol": "BTC"}),
             ("get_price_history", {"symbol": "TCS", "timeframe": "1w", "with_indicators": True, "limit": 5}),
             ("get_calendar", {"days": 30}), ("get_economy", {}), ("get_results", {"symbol": "TCS"}),
             ("get_unusual_moves", {}), ("research_stock", {"symbol": "reliance"}),
             ("get_company_research", {"symbol": "reliance"}),
             ("why_did_it_move", {"symbol": "RELIANCE"}),
             ("get_market", {"market_code": "IN"}), ("backtest_rule", {"symbol": "TCS", "rule": "dip"}),
             ("scan_market", {"market_code": "US", "sector": "technology"}),
             ("get_news", {"symbol": "TCS"}), ("get_forecast", {"symbol": "BTC"}), ("get_data_status", {}),
             ("get_portfolio", {}), ("get_portfolio_checkup", {}), ("get_portfolio_research", {}),
             ("get_what_matters", {}), ("get_tax_dates", {}), ("get_monthly_review", {}), ("get_red_flags", {}),
             ("get_money_leaks", {}), ("what_if", {"india_pct": -20}), ("get_leo_reports", {}),
             ("get_price_habits", {"symbol": "TCS"})]

    async def work(client):
        assert {t.name for t in (await client.list_tools()).tools} == {name for name, _ in calls}
        found = {}
        for name, arguments in calls:
            result = await client.call_tool(name, arguments)
            assert not result.is_error, (name, result.content)
            found[name] = json.loads(result.content[0].text)
        return found
    got = session(server, work)
    assert got["get_quote"]["status"] == "demo"
    assert len(got["get_price_history"]["candles"]) == 5
    assert {e["kind"] for e in got["research_stock"]["evidence"]} >= {"price", "indicator", "fundamental", "news"}
    assert all(r["sector"] == "Technology" for r in got["scan_market"]["stocks"])
    assert got["get_portfolio"]["total"]["value"] and got["get_portfolio"]["against_nifty50"]["left_out"] == []
    assert database.rows("SELECT * FROM candles") == []  # it used its own demo folder
