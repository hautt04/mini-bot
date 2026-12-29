"""Sync Markdown articles to a Gemini File Search store, uploading only what changed.

The content hash is stored as metadata on each remote document, so the job needs no
local state and still detects changes when it runs in a fresh container.
"""
import hashlib
import io
import logging
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx2
from google import genai
from google.genai import errors, types

from scraper import Article

log = logging.getLogger(__name__)

CHUNK_TOKENS = 400
OVERLAP_TOKENS = 40
WORKERS = 4
POLL_SECONDS = 10
STALL_TIMEOUT = 900
RETRY_CODES = {429, 500, 502, 503, 504}
RETRY_SECONDS = 5
ACTIVE = types.DocumentState.STATE_ACTIVE
FAILED = types.DocumentState.STATE_FAILED


@dataclass
class RemoteDoc:
    name: str
    hash: str
    state: types.DocumentState


def with_retry(call, attempts: int = 5):
    """Run call(), backing off on rate limits, server errors and dropped connections."""
    for attempt in range(attempts):
        try:
            return call()
        except (errors.APIError, httpx2.TransportError) as exc:
            temporary = isinstance(exc, httpx2.TransportError) or exc.code in RETRY_CODES
            if not temporary or attempt == attempts - 1:
                raise
            time.sleep(RETRY_SECONDS * 2**attempt)


def upload_text(article: Article) -> str:
    """Repeat the URL under each section heading so most chunks can be cited."""
    return re.sub(r"^(#{2,3} .+)$", rf"\1\n\nArticle URL: {article.url}", article.markdown, flags=re.M)


def content_hash(article: Article) -> str:
    settings = f"{CHUNK_TOKENS}/{OVERLAP_TOKENS}\n"  # new chunk settings also trigger a re-upload
    return hashlib.sha256((settings + upload_text(article)).encode()).hexdigest()


def estimate_chunks(text: str) -> int:
    """The API does not report chunk counts, so estimate at ~4 characters per token."""
    tokens = len(text) / 4
    return max(1, math.ceil((tokens - OVERLAP_TOKENS) / (CHUNK_TOKENS - OVERLAP_TOKENS)))


def get_or_create_store(client: genai.Client, display_name: str) -> str:
    for store in client.file_search_stores.list():
        if store.display_name == display_name:
            return store.name
    return client.file_search_stores.create(config={"display_name": display_name}).name


def remote_documents(client: genai.Client, store: str) -> dict[str, list[RemoteDoc]]:
    """Map article id -> the versions of it that are in the store."""
    found: dict[str, list[RemoteDoc]] = {}
    for doc in with_retry(lambda: list(client.file_search_stores.documents.list(parent=store))):
        meta = {m.key: m.string_value for m in doc.custom_metadata or []}
        if meta.get("article_id"):
            found.setdefault(meta["article_id"], []).append(RemoteDoc(doc.name, meta.get("hash", ""), doc.state))
    return found


def upload(client: genai.Client, store: str, article: Article) -> bool:
    """Send one article for indexing. Returns False if the request itself failed."""
    config = {
        "display_name": f"{article.slug}.md",
        "mime_type": "text/markdown",
        "custom_metadata": [
            {"key": "article_id", "string_value": article.id},
            {"key": "hash", "string_value": content_hash(article)},
            {"key": "url", "string_value": article.url},
        ],
        "chunking_config": {
            "white_space_config": {
                "max_tokens_per_chunk": CHUNK_TOKENS,
                "max_overlap_tokens": OVERLAP_TOKENS,
            }
        },
    }
    data = upload_text(article).encode()
    try:
        with_retry(
            lambda: client.file_search_stores.upload_to_file_search_store(
                file=io.BytesIO(data), file_search_store_name=store, config=config
            )
        )
        return True
    except Exception as exc:  # one bad article must not stop the others
        log.error("upload failed %s: %s", article.slug, exc)
        return False


def wait_until_indexed(
    client: genai.Client, store: str, articles: list[Article], before: dict[str, list[RemoteDoc]]
) -> dict[str, str]:
    """Wait for the new documents to become searchable. Returns article id -> document name.

    This checks document states because upload operations can stay "not done" forever,
    even after the document itself is ready.
    """
    old_names = {doc.name for docs in before.values() for doc in docs}
    waiting = {a.id: a for a in articles}
    ready: dict[str, str] = {}
    last_progress = time.time()
    while waiting:
        remote = remote_documents(client, store)
        for id, article in list(waiting.items()):
            digest = content_hash(article)
            new = [d for d in remote.get(id, []) if d.name not in old_names and d.hash == digest]
            active = next((d.name for d in new if d.state == ACTIVE), None)
            if active:
                ready[id] = active
            elif any(d.state == FAILED for d in new):
                log.error("indexing failed %s", article.slug)
            else:
                continue
            del waiting[id]
            last_progress = time.time()
        if waiting and time.time() - last_progress > STALL_TIMEOUT:
            log.error("no progress for %ds, giving up on %d articles", STALL_TIMEOUT, len(waiting))
            break
        if waiting:
            log.info("indexing: %d ready, %d waiting", len(ready), len(waiting))
            time.sleep(POLL_SECONDS)
    return ready


def delete_old_versions(client: genai.Client, docs: list[RemoteDoc], keep: str) -> None:
    for doc in docs:
        if doc.name != keep:
            try:
                with_retry(lambda: client.file_search_stores.documents.delete(name=doc.name, config={"force": True}))
            except (errors.APIError, httpx2.TransportError) as exc:  # the next run tries again
                log.warning("could not delete old version %s: %s", doc.name, exc)


def sync(client: genai.Client, store: str, articles: list[Article]) -> dict[str, int]:
    """Upload new and changed articles, then remove the versions they replace."""
    before = remote_documents(client, store)
    current = {}  # article id -> document that already holds today's content
    for a in articles:
        match = next((d.name for d in before.get(a.id, []) if d.hash == content_hash(a) and d.state == ACTIVE), None)
        if match:
            current[a.id] = match
    delta = [a for a in articles if a.id not in current]
    log.info("%d unchanged, %d to upload", len(current), len(delta))

    with ThreadPoolExecutor(WORKERS) as pool:
        sent = [a for a, ok in zip(delta, pool.map(lambda a: upload(client, store, a), delta)) if ok]
    ready = wait_until_indexed(client, store, sent, before)

    # Old versions go only after the new one is searchable.
    for id, name in (current | ready).items():
        delete_old_versions(client, before.get(id, []), keep=name)

    done = [a for a in delta if a.id in ready]
    for a in done:
        log.info("%-7s %s", "updated" if a.id in before else "added", a.slug)
    updated = sum(a.id in before for a in done)
    return {
        "added": len(done) - updated,
        "updated": updated,
        "skipped": len(current),
        "failed": len(delta) - len(done),
        "files_embedded": len(done),
        "chunks_embedded_estimate": sum(estimate_chunks(upload_text(a)) for a in done),
    }
