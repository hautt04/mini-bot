"""Fetch help-center articles through the Zendesk API and turn them into clean Markdown."""
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import requests
from bs4 import BeautifulSoup
from markdownify import markdownify

API_URL = "https://support.optisigns.com/api/v2/help_center/en-us/articles.json"

HEADINGS = ["h1", "h2", "h3", "h4", "h5", "h6"]


@dataclass
class Article:
    id: str
    slug: str
    url: str
    markdown: str


def fetch_articles(limit: int = 0) -> list[dict]:
    """Return raw articles, following pagination. limit=0 means every article."""
    articles, url, params = [], API_URL, {"per_page": 100, "sort_by": "created_at", "sort_order": "asc"}
    while url:
        res = requests.get(url, params=params, timeout=30)
        res.raise_for_status()
        page = res.json()
        articles += [a for a in page["articles"] if a.get("body") and not a.get("draft")]
        if limit and len(articles) >= limit:
            return articles[:limit]
        url, params = page.get("next_page"), None  # next_page already holds the params
    return articles


def make_slug(html_url: str) -> str:
    """'.../articles/123-How-To-X' -> '123-how-to-x' (the id keeps slugs unique)."""
    tail = unquote(html_url.rstrip("/").split("/")[-1]).lower()
    return re.sub(r"[^a-z0-9]+", "-", tail).strip("-")


def is_blank(tag) -> bool:
    return not tag.get_text(strip=True) and not tag.find("img")


def html_to_markdown(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "noscript"]):
        tag.decompose()
    for frame in soup("iframe"):  # keep embedded videos as plain links
        src = frame.get("src")
        if not src:
            frame.decompose()
            continue
        link = soup.new_tag("a", href=src)
        link.string = "Embedded video"
        frame.replace_with(link)
    for table in soup("table"):  # NOTE/TIP boxes are one-column tables -> blockquotes
        if any(len(row(["td", "th"])) != 1 for row in table("tr")):
            continue  # a real data table
        quote = soup.new_tag("blockquote")
        for cell in table(["td", "th"]):
            block = soup.new_tag("div")
            block.extend(list(cell.contents))
            quote.append(block)
        table.replace_with(quote)
    for tag in soup(["a", "tr"]):
        if is_blank(tag):
            tag.decompose()
    for heading in soup(HEADINGS):
        if not heading.get_text(strip=True):
            heading.name = "p"  # no text: keep only the image, if there is one
    text = markdownify(
        str(soup),
        heading_style="ATX",
        bullets="-",
        keep_inline_images_in=["td", "th", *HEADINGS],
        table_infer_header=True,
    )
    text = text.replace("\u00a0", " ")
    text = "\n".join(line.rstrip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def to_article(raw: dict) -> Article:
    url = raw["html_url"]
    markdown = f"# {raw['title'].strip()}\n\nArticle URL: {url}\n\n{html_to_markdown(raw['body'])}\n"
    return Article(id=str(raw["id"]), slug=make_slug(url), url=url, markdown=markdown)


def scrape(out_dir: Path, limit: int = 0) -> list[Article]:
    """Scrape, save every article as <slug>.md, and return them."""
    out_dir.mkdir(parents=True, exist_ok=True)
    articles = [to_article(raw) for raw in fetch_articles(limit)]
    for article in articles:
        (out_dir / f"{article.slug}.md").write_text(article.markdown, encoding="utf-8", newline="\n")
    return articles
