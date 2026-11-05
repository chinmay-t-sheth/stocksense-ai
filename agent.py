from typing import TypedDict
from langgraph.graph import StateGraph, END
from classifier import classify_query, extract_entities
from rag import retrieve
from evaluator import score_confidence
from data import get_stock_data
from dotenv import load_dotenv
from groq import Groq
import os

load_dotenv()
client = None
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")


def get_groq_client():
    global client
    if client is None:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is not configured")
        client = Groq(api_key=api_key)
    return client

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
        db = None
        try:
            from database import SessionLocal
            from ranker import get_rankings_from_db
            db = SessionLocal()
            rankings = get_rankings_from_db(db, top_n=10)
            if rankings:
                fetched["rankings"] = rankings
                print(f"[fetcher] loaded {len(rankings)} rankings from DB")
            else:
                print("[fetcher] no rankings in DB — running live ranker...")
                fetched["rankings"] = []
        except Exception as e:
            print(f"[fetcher] ranking DB fetch failed: {e}")
            fetched["rankings"] = []
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception as e:
                    print(f"[fetcher] ranking DB close failed: {e}")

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
                            "as_of": r.get("data_as_of", "unknown"),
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
        found = None
        for turn in reversed(state["history"]):
            entities = extract_entities(turn.get("query", ""))
            if entities:
                found = entities[-1]
                break
        if found:
            query = f"{found} {query}"
            print(f"[retriever] injected entity from history: {found}")

    chunks = retrieve(query, n_results=5)
    print(f"[retriever] got {len(chunks)} chunks for: '{query}'")
    return {**state, "retrieved_chunks": chunks}

def build_messages(state: AgentState) -> list[dict]:
    chunks = state["retrieved_chunks"]
    fetched = state.get("fetched_data", {})
    history = state.get("history", [])

    context_parts = ["=== Retrieved Context ==="]
    for chunk in chunks:
        context_parts.append(chunk)

    if fetched.get("rankings"):
        rankings = fetched["rankings"]
        as_of = rankings[0].get("as_of") or rankings[0].get("ranked_at", "unknown")
        stale_value = rankings[0].get("stale")
        stale_label = "yes" if stale_value is True else "no" if stale_value is False else "unknown"
        context_parts.append(
            f"\n=== Intraday Rankings (data as of {as_of}; stale: {stale_label}) ==="
        )
        context_parts.append("Rank | Symbol | Score | Magnitude | Trend | Bias | Direction")
        for r in rankings:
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
                    f"Sector {data.get('sector')}, Source {data.get('source', 'unknown')}, "
                    f"Fetched {data.get('fetched_at', 'unknown')}, Stale {data.get('stale', False)}"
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
            "Combined Score = 50% Magnitude + 50% Trend. Higher score means stronger historical "
            "intraday movement and persistence within this candidate universe; it is not a forecast. "
            "Explain WHY each stock ranks well using its magnitude bias (UPWARD/DOWNWARD/BOTH SIDES), "
            "trend direction, R² score, and HA score. "
            "Do NOT use PE ratio, ROE, or other fundamental metrics — this is about intraday price action. "
            "Keep answers to 5-8 sentences. Be specific, cite the scores and ranking as-of date. "
            "Do not recommend a trade, predict direction, or imply expected profit."
        )
    else:
        system_content = (
            "You are StockSense AI, a stock research assistant for Indian NSE markets. "
            "Answer using ONLY the provided context. Be specific, cite numbers. "
            "State when a source is stale or a snapshot. Do not claim a metric is high, low, good, "
            "bad, or better than peers unless the context contains the relevant benchmark. "
            "Treat provider debt-to-equity values as raw provider values; do not infer leverage. "
            "Do not provide investment advice. Keep answers to 3-5 sentences. "
            "If context is insufficient, say so clearly."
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

    return messages


def stream_llm(messages: list[dict], client=None):
    """Yield provider deltas as they arrive."""
    provider = client or get_groq_client()
    stream = provider.chat.completions.create(
        model=GROQ_MODEL,
        max_completion_tokens=1200,
        reasoning_effort="low",
        include_reasoning=False,
        messages=messages,
        stream=True,
        timeout=45,
    )
    for chunk in stream:
        delta = chunk.choices[0].delta.content
        if delta:
            yield delta


def build_evaluation_context(state: AgentState) -> list[str]:
    """Include every source of facts available to the answer in its score context."""
    context = list(state.get("retrieved_chunks", []))
    for key, value in state.get("fetched_data", {}).items():
        if key == "rankings":
            context.extend(str(row) for row in value)
        else:
            context.append(f"{key}: {value}")
    return context


# --- Node 4: Answerer ---
def answerer_node(state: AgentState) -> AgentState:
    messages = build_messages(state)
    response = get_groq_client().chat.completions.create(
        model=GROQ_MODEL,
        max_completion_tokens=1200,
        reasoning_effort="low",
        include_reasoning=False,
        messages=messages,
        timeout=45,
    )

    answer = response.choices[0].message.content
    if not answer or len(answer.strip()) < 30 or getattr(response.choices[0], "finish_reason", None) == "length":
        raise RuntimeError("LLM returned an incomplete answer")
    print(f"[answerer] generated answer ({len(answer)} chars)")

    evaluation_context = build_evaluation_context(state)
    evaluation = score_confidence(answer, evaluation_context)
    print(f"[answerer] confidence={evaluation['confidence_label']}")

    # Append to history
    updated_history = state.get("history", []) + [{"query": state["query"], "answer": answer}]

    return {**state, "answer": answer, "evaluation": evaluation, "history": updated_history}


def stream_query_events(query: str, history: list = None):
    """Run planning/retrieval once, then stream actual LLM deltas and a final result."""
    state = {
        "query": query,
        "query_type": "",
        "entities": [],
        "fetched_data": {},
        "retrieved_chunks": [],
        "answer": "",
        "evaluation": {},
        "history": history or [],
    }
    state = planner_node(state)
    state = fetcher_node(state)
    state = retriever_node(state)
    pieces = []
    for delta in stream_llm(build_messages(state)):
        pieces.append(delta)
        yield {"type": "token", "text": delta}
    answer = "".join(pieces)
    if len(answer.strip()) < 30:
        raise RuntimeError("LLM returned an incomplete streamed answer")
    evaluation_context = build_evaluation_context(state)
    evaluation = score_confidence(answer, evaluation_context)
    updated_history = state["history"] + [{"query": query, "answer": answer}]
    yield {
        "type": "done",
        "result": {
            "answer": answer,
            "query_type": state["query_type"],
            "evaluation": evaluation,
            "history": updated_history,
        },
    }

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
