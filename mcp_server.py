from mcp.server.fastmcp import FastMCP
from data import get_stock_data, STOCKS
from rag import retrieve

mcp = FastMCP("StockSense AI")

@mcp.tool()
def get_stock_info(symbol: str) -> dict:
    """
    Get fundamental data for an NSE-listed stock, including source and freshness.
    Returns price, PE, PB, ROE, sector, and Screener ratios.
    symbol: NSE ticker e.g. TCS, RELIANCE, INFY
    """
    symbol = symbol.upper().strip()
    if symbol not in STOCKS:
        return {"error": f"{symbol} not supported", "supported": STOCKS}
    return get_stock_data(symbol)

@mcp.tool()
def search_stocks(query: str) -> list[str]:
    """
    Semantic search over indexed stock data.
    Returns top 5 relevant text chunks for the query.
    query: natural language e.g. 'stocks with high ROE in IT sector'
    """
    return retrieve(query, n_results=5)

@mcp.tool()
def list_supported_stocks() -> list[str]:
    """
    Returns all NSE stock symbols supported by StockSense AI.
    """
    return STOCKS

if __name__ == "__main__":
    mcp.run(transport="stdio")
