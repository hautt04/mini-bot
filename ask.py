"""Ask the assistant a question: python ask.py "How do I add a YouTube video?" """
import os
import re
import sys

from dotenv import load_dotenv
from google import genai
from google.genai import types

from uploader import get_or_create_store

SYSTEM_PROMPT = """You are OptiBot, the customer-support bot for OptiSigns.com.
• Tone: helpful, factual, concise.
• Only answer using the uploaded docs.
• Max 5 bullet points; else link to the doc.
• Cite up to 3 "Article URL:" lines per reply."""


MODELS = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash"]


def with_citations(answer: str) -> str:
    """Repeat inline article links as "Article URL:" lines when the model left those out."""
    if "Article URL:" in answer:
        return answer
    urls = re.findall(r"https://support\.optisigns\.com/hc/[^\s)\]>*]+", answer)
    lines = [f"Article URL: {url.rstrip('.,')}" for url in dict.fromkeys(urls)][:3]
    return "\n\n".join([answer, "\n".join(lines)]) if lines else answer


def ask(client: genai.Client, store: str, question: str) -> str:
    """Answer from the uploaded docs, moving to the next model if one is busy."""
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=[types.Tool(file_search=types.FileSearch(file_search_store_names=[store]))],
        http_options=types.HttpOptions(timeout=60_000, retry_options=types.HttpRetryOptions(attempts=1)),
    )
    models = [os.environ["MODEL"]] if os.getenv("MODEL") else MODELS
    for model in models:
        try:
            response = client.models.generate_content(model=model, contents=question, config=config)
            if response.text:
                return f"{with_citations(response.text)}\n\n({model})"
            print(f"{model}: empty answer", file=sys.stderr)
        except Exception as exc:  # busy, rate limited or timed out
            print(f"{model}: {str(exc)[:200]}", file=sys.stderr)
    sys.exit("No model could answer, try again in a few minutes.")


if __name__ == "__main__":
    load_dotenv()
    question = " ".join(sys.argv[1:]) or "How do I add a YouTube video?"
    client = genai.Client(api_key=os.environ["API_KEY"])
    store = get_or_create_store(client, os.getenv("STORE_NAME") or "minibot-kb")
    print(f"Q: {question}\n\n{ask(client, store, question)}")
