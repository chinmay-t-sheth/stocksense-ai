import os
from groq import Groq
from dotenv import load_dotenv

load_dotenv()
client = Groq(api_key=os.getenv("GROQ_API_KEY"))
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")

def stream_answer(prompt: str, history: list = []):
    """Yields tokens from Groq as they arrive."""
    messages = [
        {
            "role": "system",
            "content": (
                "You are StockSense AI, a stock research assistant for Indian NSE markets. "
                "Answer using ONLY the provided context. Be specific, cite numbers. "
                "Keep answers to 3-5 sentences. If context is insufficient, say so clearly."
            )
        }
    ]

    for turn in history[-4:]:
        messages.append({"role": "user", "content": turn["query"]})
        messages.append({"role": "assistant", "content": turn["answer"]})

    messages.append({"role": "user", "content": prompt})

    stream = client.chat.completions.create(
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
            yield delta.replace('\n', '\\n')
