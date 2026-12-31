# mini-bot

A small support assistant. It scrapes a public help center into Markdown, syncs the
articles to a Gemini File Search store through the API, and answers questions with cited URLs.

## Setup

Needs Python 3.11+ and a Gemini API key from https://aistudio.google.com.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.sample .env           # then put your key in .env
```

## Run locally

```bash
python main.py                                  # scrape + upload the delta
python ask.py "How do I add a YouTube video?"   # ask the assistant
```

With Docker (runs once, exits 0):

```bash
docker build -t main.py .
docker run -e API_KEY=... main.py
```

Optional variables: `ARTICLE_LIMIT` (0 = all), `STORE_NAME`, `MODEL`.
Tests: `pip install -r requirements-dev.txt && pytest`.

## How it works

- **Scrape:** Zendesk API → HTML cleanup → `articles/<id>-<slug>.md`. Headings, code blocks,
  images and relative links are kept. See [`samples/`](samples) for three results.
- **Delta:** each remote document stores its article id and a SHA-256 hash as metadata, so a fresh
  container needs no local state. A new version is uploaded before the old one is deleted.
- **Chunking:** 400 tokens with a 40-token overlap, roughly one how-to section per chunk. The article
  URL is repeated under each section heading so most chunks can be cited.
- **Logs:** `added`, `updated`, `skipped`, `failed`, files and chunks. The API does not return chunk
  counts, so that number is an estimate (~4 characters per token).

## Daily job

GitHub Actions builds the image and runs it every day at 01:17 UTC.
[Job logs](https://github.com/hautt04/mini-bot/actions/workflows/daily.yml)

## Sample answer

`ask.py` asks Gemini with the uploaded File Search store attached:

![Assistant answering from the File Search store with a cited article URL](docs/answer.png)

AI Studio has no File Search option in its Tools panel, so it cannot use that store. This check of the same
system prompt there uses one article from `samples/`, attached by hand:

![The same prompt and question in AI Studio](docs/ai-studio.png)
