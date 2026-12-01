"""MCP tools over the same stored, labelled data the web app uses.

Transport is stdio, so nothing may be printed to standard output. Logging goes
to standard error.
"""

from typing import Literal

from mcp.server.fastmcp import FastMCP

from database import SessionLocal, run_migrations
from query import MetricKey, QueryPlan, execute
from rankings import latest_ranking
from store import load_companies, seed_from_snapshot
from universe import SYMBOLS

mcp = FastMCP("StockSense")


def _data() -> tuple[list[dict], dict | None]:
    with SessionLocal() as db:
        return load_companies(db), latest_ranking(db)


@mcp.tool()
def list_supported_stocks() -> list[str]:
    """List the NSE symbols this server has data for."""
    return list(SYMBOLS)


@mcp.tool()
def get_stock_info(symbol: str) -> dict:
    """Stored figures and description for one company, with source and timestamps.

    symbol: NSE ticker such as TCS or RELIANCE.
    """
    symbol = symbol.upper().strip()
    companies, _ = _data()
    for record in companies:
        if record["symbol"] == symbol:
            return record
    return {"error": f"{symbol} is not covered", "supported": list(SYMBOLS)}


@mcp.tool()
def screen_stocks(sort_by: MetricKey, order: Literal["asc", "desc"] = "desc", sector: str = "",
                  limit: int = 10) -> dict:
    """Order covered companies by one figure, optionally within a sector.

    order: "desc" (highest first) or "asc". sector: for example "Technology".
    """
    companies, _ = _data()
    plan = QueryPlan(intent="screen", sort_by=sort_by, order=order, limit=limit,
                     sectors=[sector] if sector else [])
    return execute(plan, companies).to_dict()


@mcp.tool()
def get_intraday_ranking(limit: int = 10) -> dict:
    """The latest published ranking by past intraday movement and trend steadiness."""
    companies, ranking = _data()
    return execute(QueryPlan(intent="ranking", limit=limit), companies, ranking).to_dict()


if __name__ == "__main__":
    run_migrations()
    with SessionLocal() as db:
        seed_from_snapshot(db)
    mcp.run(transport="stdio")
