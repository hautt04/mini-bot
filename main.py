"""Daily job: scrape the help center, then upload only new or changed articles."""
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google import genai

from scraper import scrape
from uploader import get_or_create_store, sync

log = logging.getLogger("main")


def main() -> int:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)

    api_key = os.getenv("API_KEY")
    if not api_key:
        log.error("API_KEY is not set")
        return 1

    articles = scrape(Path("articles"), limit=int(os.getenv("ARTICLE_LIMIT") or 0))
    log.info("scraped %d articles", len(articles))

    client = genai.Client(api_key=api_key)
    store = get_or_create_store(client, os.getenv("STORE_NAME") or "minibot-kb")
    log.info("store: %s", store)
    counts = sync(client, store, articles)
    log.info("DONE %s", " ".join(f"{key}={value}" for key, value in counts.items()))
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
