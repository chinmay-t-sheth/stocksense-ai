import os
from groq import Groq
from dotenv import load_dotenv

load_dotenv()
client = Groq(api_key=os.getenv("GROQ_API_KEY"))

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
        model="llama-3.3-70b-versatile",
        max_tokens=512,
        messages=messages,
        stream=True
    )

    for chunk in stream:
        delta = chunk.choices[0].delta.content
        if delta:
            yield delta.replace('\n', '\\n')