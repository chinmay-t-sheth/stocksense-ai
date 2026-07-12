from typing import TypedDict
from langgraph.graph import StateGraph, END
from classifier import classify_query
from rag import retrieve
from evaluator import score_confidence
from data import get_stock_data
from dotenv import load_dotenv
from groq import Groq
import os

load_dotenv()
client = Groq(api_key=os.getenv("GROQ_API_KEY"))

# --- State ---
class AgentState(TypedDict):
    query: str
    query_type: str
    entities: list
    fetched_data: dict
    retrieved_chunks: list
    answer: str
    evaluation: dict
    history: list  # conversation memory

# --- Node 1: Planner ---
def planner_node(state: AgentState) -> AgentState:
    result = classify_query(state["query"])
    print(f"[planner] type={result['query_type']} entities={result['entities']}")
    return {
        **state,
        "query_type": result["query_type"],
        "entities": result["entities"]
    }

# --- Node 2: Fetcher ---
def fetcher_node(state: AgentState) -> AgentState:
    entities = state["entities"]
    fetched = {}

    if state["query_type"] == "ranking":
        # Step 1: Try pre-computed rankings from Postgres
        try:
            from database import SessionLocal
            from ranker import get_rankings_from_db
            db = SessionLocal()
            rankings = get_rankings_from_db(db, top_n=10)
            db.close()
            if rankings:
                fetched["rankings"] = rankings
                print(f"[fetcher] loaded {len(rankings)} rankings from DB")
            else:
                print("[fetcher] no rankings in DB — running live ranker...")
                fetched["rankings"] = []
        except Exception as e:
            print(f"[fetcher] ranking DB fetch failed: {e}")
            fetched["rankings"] = []

        # Step 2: If DB had nothing, run the ranker live (quick mode ~50 stocks)
        if not fetched["rankings"]:
            try:
                from ranker import get_top_stocks
                live_results = get_top_stocks(top_n=10, quick=True)
                if live_results:
                    # Format live results to match DB format
                    formatted = []
                    for i, r in enumerate(live_results):
                        formatted.append({
                            "rank": i + 1,
                            "symbol": r.get("symbol", ""),
                            "combined_score": r.get("combined_score", 0),
                            "mag_norm": r.get("mag_norm", 0),
                            "trend_norm": r.get("trend_norm", 0),
                            "mag_bias": r.get("mag_mag_bias", ""),
                            "trend_direction": r.get("trend_direction", ""),
                            "avg_r2": r.get("avg_r2", 0),
                            "avg_ha_score": r.get("avg_ha_score", 0),
                            "mag_p_abs2": r.get("mag_p_abs2", 0),
                            "ranked_at": "live"
                        })
                    fetched["rankings"] = formatted
                    print(f"[fetcher] live ranker returned {len(formatted)} stocks")
            except Exception as e:
                print(f"[fetcher] live ranker failed: {e}")

        return {**state, "fetched_data": fetched}

    if entities:
        for symbol in entities[:2]:
            try:
                fetched[symbol] = get_stock_data(symbol)
                print(f"[fetcher] fetched {symbol}")
            except Exception as e:
                print(f"[fetcher] failed {symbol}: {e}")
    return {**state, "fetched_data": fetched}

# --- Node 3: Retriever ---
def retriever_node(state: AgentState) -> AgentState:
    query = state["query"]

    # If no entities, search all history for last mentioned stock
    if not state["entities"] and state.get("history"):
        from data import STOCKS
        found = None
        for turn in reversed(state["history"]):
            for s in STOCKS:
                if s.lower() in turn["query"].lower():
                    found = s
                    break
            if found:
                break
        if found:
            query = f"{found} {query}"
            print(f"[retriever] injected entity from history: {found}")

    chunks = retrieve(query, n_results=5)
    print(f"[retriever] got {len(chunks)} chunks for: '{query}'")
    return {**state, "retrieved_chunks": chunks}

# --- Node 4: Answerer ---
def answerer_node(state: AgentState) -> AgentState:
    chunks = state["retrieved_chunks"]
    fetched = state.get("fetched_data", {})
    history = state.get("history", [])

    context_parts = ["=== Retrieved Context ==="]
    for chunk in chunks:
        context_parts.append(chunk)

    if fetched.get("rankings"):
        context_parts.append("\n=== Today's Intraday Rankings ===")
        context_parts.append("Rank | Symbol | Score | Magnitude | Trend | Bias | Direction")
        for r in fetched["rankings"]:
            context_parts.append(
                f"#{r['rank']} {r['symbol']} — Combined: {r['combined_score']}, "
                f"Magnitude: {r['mag_norm']}, Trend: {r['trend_norm']}, "
                f"Bias: {r['mag_bias']}, Direction: {r['trend_direction']}, "
                f"R²: {r['avg_r2']}, HA Score: {r['avg_ha_score']}"
            )
    elif fetched:
        context_parts.append("\n=== Live Data ===")
        for symbol, data in fetched.items():
            if symbol != "rankings":
                context_parts.append(
                    f"{symbol}: Price ₹{data.get('current_price')}, "
                    f"PE {data.get('pe_ratio')}, ROE {data.get('roe')}, "
                    f"Sector {data.get('sector')}"
                )

    context = "\n".join(context_parts)

    # Choose system prompt based on whether we have ranking data
    has_rankings = bool(fetched.get("rankings"))

    if has_rankings:
        system_content = (
            "You are StockSense AI, a stock research assistant for Indian NSE markets. "
            "The user is asking about INTRADAY stock rankings. "
            "You MUST answer using the provided ranking data which is based on a two-pass intraday ranker: "
            "(1) MAGNITUDE — how aggressively a stock moves intraday (2%+ and 3%+ daily moves), "
            "(2) TREND-PERSISTENCE — R² trend quality and Heikin-Ashi consistency (how cleanly it trends). "
            "Combined Score = 50% Magnitude + 50% Trend. Higher score = better for intraday trading. "
            "Explain WHY each stock ranks well using its magnitude bias (UPWARD/DOWNWARD/BOTH SIDES), "
            "trend direction, R² score, and HA score. "
            "Do NOT use PE ratio, ROE, or other fundamental metrics — this is about intraday price action. "
            "Keep answers to 5-8 sentences. Be specific, cite the scores."
        )
    else:
        system_content = (
            "You are StockSense AI, a stock research assistant for Indian NSE markets. "
            "Answer using ONLY the provided context. Be specific, cite numbers. "
            "Keep answers to 3-5 sentences. If context is insufficient, say so clearly."
        )

    messages = [
        {
            "role": "system",
            "content": system_content
        }
    ]

    # Add previous turns
    for turn in history[-4:]:  # last 4 turns max
        messages.append({"role": "user", "content": turn["query"]})
        messages.append({"role": "assistant", "content": turn["answer"]})

    # Current query with context
    messages.append({
        "role": "user",
        "content": f"Context:\n{context}\n\nQuestion: {state['query']}"
    })

    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        max_tokens=512,
        messages=messages
    )

    answer = response.choices[0].message.content
    print(f"[answerer] generated answer ({len(answer)} chars)")

    evaluation = score_confidence(answer, chunks)
    print(f"[answerer] confidence={evaluation['confidence_label']}")

    # Append to history
    updated_history = history + [{"query": state["query"], "answer": answer}]

    return {**state, "answer": answer, "evaluation": evaluation, "history": updated_history}

# --- Build Graph ---
def build_agent():
    graph = StateGraph(AgentState)
    graph.add_node("planner", planner_node)
    graph.add_node("fetcher", fetcher_node)
    graph.add_node("retriever", retriever_node)
    graph.add_node("answerer", answerer_node)
    graph.set_entry_point("planner")
    graph.add_edge("planner", "fetcher")
    graph.add_edge("fetcher", "retriever")
    graph.add_edge("retriever", "answerer")
    graph.add_edge("answerer", END)
    return graph.compile()

agent = build_agent()

def run_query(query: str, history: list = None) -> dict:
    if history is None:
        history = []
    result = agent.invoke({
        "query": query,
        "query_type": "",
        "entities": [],
        "fetched_data": {},
        "retrieved_chunks": [],
        "answer": "",
        "evaluation": {},
        "history": history
    })
    return {
        "answer": result["answer"],
        "query_type": result["query_type"],
        "evaluation": result["evaluation"],
        "history": result["history"]
    }

if __name__ == "__main__":
    # Test multi-turn
    history = []
    questions = [
        "Tell me about TCS fundamentals",
        "How does its ROE compare to the sector?",
        "Is it a good buy at current price?"
    ]
    for q in questions:
        print(f"\nQ: {q}")
        result = run_query(q, history)
        history = result["history"]
        print(f"A: {result['answer']}")
        print(f"Confidence: {result['evaluation']['confidence_label']}")
        print("---")