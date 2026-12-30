from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx2

import ask
import scraper
import uploader
from scraper import Article, html_to_markdown, make_slug


def article(text="hello", id="1"):
    return Article(id=id, slug=f"{id}-a", url="https://x/1-a", markdown=f"# A\n\n## Steps\n\n{text}\n")


class FakeStore:
    """In-memory File Search store; new uploads get the state `result`."""

    def __init__(self, docs=(), result=uploader.ACTIVE):
        self.docs, self.result, self.uploads = {d.name: d for d in docs}, result, 0
        self.file_search_stores = self.documents = self

    def list(self, parent):
        return list(self.docs.values())

    def delete(self, name, config):
        del self.docs[name]

    def upload_to_file_search_store(self, file, file_search_store_name, config):
        self.uploads += 1
        meta = {m["key"]: m["string_value"] for m in config["custom_metadata"]}
        name = f"new{meta['article_id']}"
        self.docs[name] = doc(name, meta["article_id"], meta["hash"], self.result)


def doc(name, id, digest, state=uploader.ACTIVE):
    meta = [SimpleNamespace(key="article_id", string_value=id), SimpleNamespace(key="hash", string_value=digest)]
    return SimpleNamespace(name=name, custom_metadata=meta, state=state)


def test_markdown_keeps_content_and_drops_noise():
    md = html_to_markdown(
        '<nav>menu</nav><script>x()</script><h2 id="a"><span>Setup</span></h2>'
        '<p>See <a href="/hc/en-us/articles/1">this</a> and <a href="#a">top</a></p>'
        "<pre><code>line 1\n  line 2</code></pre>"
        '<figure class="wysiwyg-table"><table><tbody><tr><td><p>NOTE: careful</p></td></tr></tbody></table></figure>'
        '<iframe src="https://youtu.be/1"></iframe>'
    )
    assert "menu" not in md and "x()" not in md
    assert "## Setup" in md
    assert "[this](/hc/en-us/articles/1)" in md and "[top](#a)" in md
    assert "```\nline 1\n  line 2\n```" in md
    assert "> NOTE: careful" in md
    assert "[Embedded video](https://youtu.be/1)" in md


def test_note_boxes_become_quotes_but_data_tables_stay():
    note = "<table><tr><td><strong>NOTE</strong></td></tr><tr><td>Only vimeo.com links</td></tr></table>"
    md = html_to_markdown(note)
    assert "> **NOTE**" in md and "> Only vimeo.com links" in md and "|" not in md
    data = "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
    assert "| 1 | 2 |" in html_to_markdown(data)


def test_images_survive_and_empty_elements_are_dropped():
    md = html_to_markdown(
        '<h2></h2><h3><img src="/a.png" alt="A"/></h3><p>x<a href="/empty"></a></p>'
        "<table><tr><td>Old</td><td>New</td></tr><tr><td></td><td></td></tr>"
        '<tr><td><img src="/b.png" alt="B"/></td><td>2</td></tr></table>'
    )
    assert "#" not in md and "[](" not in md
    assert "![A](/a.png)" in md
    assert "| Old | New |\n| --- | --- |\n| ![B](/b.png) | 2 |" in md


def test_slug():
    assert make_slug("https://x/articles/12-How-to-Use-It%3F") == "12-how-to-use-it"


def test_pagination(monkeypatch):
    pages = {
        scraper.API_URL: {"articles": [{"id": 1, "body": "a"}, {"id": 2, "body": None}], "next_page": "p2"},
        "p2": {"articles": [{"id": 3, "body": "c"}], "next_page": None},
    }
    monkeypatch.setattr(scraper.requests, "get", lambda url, **_: MagicMock(json=lambda: pages[url]))
    assert [a["id"] for a in scraper.fetch_articles()] == [1, 3]


def test_only_the_delta_is_uploaded():
    same, changed, new = article(id="1"), article("new text", id="2"), article(id="3")
    store = FakeStore([doc("d1", "1", uploader.content_hash(same)), doc("d2", "2", "old")])
    counts = uploader.sync(store, "store", [same, changed, new])
    assert (counts["added"], counts["updated"], counts["skipped"], counts["failed"]) == (1, 1, 1, 0)
    assert set(store.docs) == {"d1", "new2", "new3"}

    again = uploader.sync(store, "store", [same, changed, new])
    assert again["skipped"] == 3 and store.uploads == 2


def test_failed_indexing_keeps_the_old_version():
    store = FakeStore([doc("d1", "1", "old")], result=uploader.FAILED)
    assert uploader.sync(store, "store", [article()])["failed"] == 1
    assert "d1" in store.docs


def test_gives_up_when_indexing_stalls(monkeypatch):
    monkeypatch.setattr(uploader, "STALL_TIMEOUT", -1)
    assert uploader.sync(FakeStore(result=None), "store", [article()])["failed"] == 1


def test_dropped_connection_is_retried(monkeypatch):
    monkeypatch.setattr(uploader, "RETRY_SECONDS", 0)
    call = MagicMock(side_effect=[httpx2.RemoteProtocolError("disconnected"), "ok"])
    assert uploader.with_retry(call) == "ok"


def test_every_section_carries_the_url():
    assert uploader.upload_text(article()).count("Article URL: https://x/1-a") == 1


def test_inline_links_become_article_url_lines():
    url = "https://support.optisigns.com/hc/en-us/articles/1-Pair"
    assert ask.with_citations(f"See [Pair]({url}).").endswith(f"\n\nArticle URL: {url}")
    assert ask.with_citations(f"Article URL: {url}") == f"Article URL: {url}"
    assert ask.with_citations("Not in the docs.") == "Not in the docs."
