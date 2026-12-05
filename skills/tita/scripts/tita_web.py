"""Public reviews and attributable words from reporting and research sources."""
import re
import time
from urllib.parse import parse_qsl, urlsplit

from contributions import Contribution, stable_id
from lib import amazon, arxiv, dates, grounding, http, meta_ads, news_rss, public_host
from tita_html import ArticlePage, BodyText
from tita_quotes import QUOTED, date_evidence, introduction, report_assessment


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def _url(value):
    if not public_host.is_public_address_syntax(value):
        return None
    # A signed or credential-bearing link doesn't establish public access.
    query = parse_qsl(urlsplit(value).query, keep_blank_values=True)
    if any(re.search(r"(?:token|secret|signature|credential|api.?key|password|^sig$)", key, re.I)
           for key, _ in query):
        return None
    return value


def _rows(payload):
    if isinstance(payload, list):
        for row in payload:
            if (isinstance(row, dict) and row.get("is_private") is not True
                    and row.get("is_public") is not False
                    and row.get("visibility") not in ("private", "restricted", "members_only")):
                yield row


def _reviews(event, payload, context):
    product = context["product"]
    product_url = _url(product.get("url"))
    for row in _rows(payload):
        wording = _text(row.get("review_text")) or _text(row.get("review_header"))
        if not wording:
            continue
        native = _text(row.get("review_id"))
        date = amazon.parse_review_date(row.get("review_posted_date"))
        author = _text(row.get("author_name"))
        url = _url(row.get("review_url"))
        if not url and product_url and native and re.fullmatch(r"[A-Z0-9]+", native):
            host = urlsplit(product_url).netloc
            url = f"https://{host}/gp/customer-reviews/{native}"
        cid = stable_id("amazon", "review", native, url=url or product_url,
                        author=author, published_at=date, text=wording)
        metadata = {"product_id": product.get("asin"), "product_name": product.get("name"),
                    "brand": product.get("brand"), "product_url": product_url}
        if isinstance(row.get("is_verified"), bool):
            metadata["verified_purchase"] = row["is_verified"]
        yield Contribution(cid, "amazon", "review", wording, native_id=native, author=author,
                           published_at=date, source_url=url or product_url,
                           source_link_kind="direct" if url else ("parent" if product_url else None),
                           title=_text(row.get("review_header")), metadata=metadata)


def _byline(row):
    value = row.get("author") or row.get("byline")
    return _text(value.get("name")) if isinstance(value, dict) else _text(value)


def _visible(words, *, html=False):
    if not _text(words):
        return None
    if html or re.search(r"</?(?:p|div|span|strong|em|b|i|br|a|script|style|blockquote)\b[^>]*>", words, re.I):
        body = BodyText()
        body.feed(words)
        body.close()
        return _text("".join(body.parts))
    return words


def _passage(platform, wording, *, title, url, date, author, publisher, partial):
    wording = _visible(wording)
    title = _visible(title)
    if not _text(wording) or not _url(url):
        return
    kind = "report_excerpt" if partial else "report"
    cid = stable_id(platform, kind, None, url=url, text=wording, author=author)
    evidence = {"publisher": publisher, "article_author": author}
    quotes = list(QUOTED.finditer(wording))
    introductions = [introduction(wording, quote) for quote in quotes]
    assessment = report_assessment(wording, introductions) if author and quotes else None
    yield Contribution(cid, platform, kind, wording, author=author, published_at=date,
                       source_url=url, source_link_kind="direct", title=title, partial=partial,
                       metadata={**evidence, "context_only": (bool(quotes) and not assessment) or not author,
                                 "assessment": assessment})
    for quote, intro in zip(quotes, introductions):
        if not intro or not (speaker := intro[0]):
            continue
        words = next(group for group in quote.groups() if group is not None)
        qid = stable_id(platform, "reported_quote", None, url=url, text=words, author=speaker)
        yield Contribution(qid, platform, "reported_quote", words, author=speaker,
                           published_at=date, source_url=url, source_link_kind="direct",
                           parent_id=cid, title=title, partial=partial,
                           metadata={**evidence, **date_evidence(wording, quote), "quoted_speaker": speaker,
                                     "date_basis": "report_publication"})


def _news(event, payload, context):
    for row in _rows(payload):
        title = _text(row.get("title") or row.get("clean_title"))
        url = news_rss._best_url(row)
        date = _text(row.get("published_at") or row.get("published_date") or row.get("date"))
        for key in ("content", "summary"):
            yield from _passage("news_rss", row.get(key), title=title, url=url, date=date,
                                author=_byline(row), publisher=_text(row.get("publisher")),
                                partial=key != "content")
        if not (_text(row.get("content")) or _text(row.get("summary"))):
            yield from _passage("news_rss", title, title=title, url=url, date=date,
                                author=None, publisher=_text(row.get("publisher")), partial=True)


def _search(platform, event, payload, context):
    if event == "html_excerpt":
        yield from _passage(platform, _visible(payload, html=True), title=context.get("title"),
                            url=context.get("url"), date=context.get("date"), author=None,
                            publisher=None, partial=True)
        return
    for row in _rows(payload):
        url = _url(row.get("url") or row.get("link"))
        if not url:
            continue
        date = _text(row.get("publishedDate") or row.get("publish_date") or row.get("page_age")
                     or row.get("publishedDateTime") or row.get("date"))
        if _text(date) and not re.match(r"^\d{4}-\d{2}-\d{2}", date):
            date = grounding._parse_serper_date(date)
        title = _text(row.get("title"))
        publisher = _text(row.get("publisher") or row.get("source")) or urlsplit(url).hostname
        fields = ("highlights", "excerpts", "description", "snippet", "content", "text")
        if not any(row.get(key) for key in fields):
            fields = ("title",)
        for key in fields:
            value = row.get(key)
            for words in (value if isinstance(value, list) else [value]):
                yield from _passage(platform, words, title=title, url=url, date=date,
                                    author=_byline(row), publisher=publisher, partial=True)


def _publisher_page(url, deadline, *, allow_reddit):
    def allowed(target):
        if _url(target) is None:
            return False
        if allow_reddit:
            return True
        host = (urlsplit(target).hostname or "").rstrip(".")
        return host not in {"reddit.com", "redd.it"} and not host.endswith((".reddit.com", ".redd.it"))

    if not allowed(url):
        return None
    landed = []
    html = http.get_text(
        url, accept="text/html", public_only=True, max_bytes=512 * 1024, landed=landed,
        timeout=3, retries=0, deadline_monotonic=deadline, decode_errors="replace",
        redirect_guard=allowed,
    )
    if not isinstance(html, str) or not landed or not allowed(landed[0]):
        return None
    page = ArticlePage()
    try:
        page.feed(html)
        page.close()
    except (ValueError, AssertionError):
        return None
    return landed[0], page


def tavily_passages(items, date_range, *, allow_reddit):
    """Keep partial evidence for review and date it only against the publisher."""
    pages = {}
    deadline = time.monotonic() + 8
    for item in items:
        url = _url(item["url"])
        title = item["title"]
        snippet = _visible(item["snippet"] or title)
        if not url or not snippet:
            continue
        if url not in pages:
            if len(pages) < 10 and time.monotonic() < deadline:
                pages[url] = _publisher_page(url, deadline, allow_reddit=allow_reddit)
        fetched = pages.get(url)
        wording = snippet
        published = None
        byline = None
        if fetched is not None:
            url, page = fetched
            publication_days = {stamp.date().isoformat() for value in page.published
                                if (stamp := dates.parse_date(value))}
            if len(publication_days) == 1:
                published = next(iter(publication_days))
                if not date_range[0] <= published <= date_range[1]:
                    continue
                # Use the publisher's surrounding words for date and speaker
                # attribution. A short result can omit a historical lead-in or
                # a speaker's affiliation even when the quotation is verbatim.
                excerpt = " ".join(snippet.split())
                matching = [passage for passage in "".join(page.parts).split("\n\n")
                            if excerpt in " ".join(passage.split())]
                if len(matching) == 1:
                    wording = matching[0]
                    if len(page.authors) == 1:
                        byline = next(iter(page.authors))
                else:
                    published = None

        for row in _passage("grounding", wording, title=title, url=url, date=published,
                            author=byline, publisher=urlsplit(url).hostname, partial=True):
            row.metadata["web_backend"] = "tavily"
            row.metadata["tavily_date"] = item["metadata"]["tavily_date"]
            if not row.author:
                row.published_at = None
            if row.published_at:
                row.metadata["publication_verified_from"] = "publisher_page"
            yield row


def _grounding(event, payload, context):
    yield from _search("grounding", event, payload, context)


def _perplexity(event, payload, context):
    yield from _search("perplexity", event, payload, context)


def _techmeme(event, payload, context):
    for row in _rows(payload):
        words = _text(row.get("headline"))
        yield from _passage("techmeme", words, title=words, url=row.get("link"),
                            date=_text(row.get("date")), author=None,
                            publisher=_text(row.get("source")), partial=True)


def _dripstack(event, payload, context):
    for row in _rows(payload):
        site, slug = _text(row.get("publicationSlug")), _text(row.get("slug"))
        url = _url(row.get("url")) or (f"https://{site}/{slug}" if site and slug else None)
        for field in ("subtitle", "snippet", "title"):
            yield from _passage("dripstack", row.get(field), title=_text(row.get("title")),
                                url=url, date=_text(row.get("publishedAt")),
                                author=_byline(row), publisher=site, partial=True)


def _papers(event, payload, context):
    for row in _rows(payload):
        url = _url(arxiv._alternate_url(row))
        words = _text(row.get("summary"))
        if not url or not words:
            continue
        authors = arxiv._author_names(row)
        # A paper has one joint byline, not independent votes by each author.
        byline = ", ".join(authors) or None
        native = _text(row.get("id"))
        cid = stable_id("arxiv", "abstract", native, url=url)
        yield Contribution(cid, "arxiv", "abstract", words, native_id=native, author=byline,
                           source_url=url, source_link_kind="direct", published_at=_text(row.get("published")),
                           title=_text(row.get("title")), metadata={"authors": authors})


def _ads(event, payload, context):
    if event == "transcript":
        if _text(payload):
            parent = f"meta_ads:{context['ad_id']}"
            cid = stable_id("meta_ads", "transcript", None, parent_id=parent, text=payload)
            yield Contribution(cid, "meta_ads", "transcript", payload, parent_id=parent,
                               source_url=_url(context["url"]), source_link_kind="parent",
                               published_at=context["date"], partial=True,
                               metadata={"thread_id": parent})
        return
    for row in _rows(payload):
        snapshot = meta_ads._snapshot(row)
        native = str(row.get("ad_archive_id") or "")
        url = (f"https://www.facebook.com/ads/library/?id={native}" if native.isdecimal()
               else _url(row.get("url")))
        if not url:
            continue
        body = snapshot.get("body")
        words = _text(body.get("text") if isinstance(body, dict) else body)
        title = _text(snapshot.get("title"))
        author = _text(row.get("page_name") or snapshot.get("page_name"))
        date = meta_ads.launch_date(row)
        metadata = {"author_id": str(row.get("page_id") or "") or None}
        if words or title:
            cid = stable_id("meta_ads", "advertisement", native, url=url)
            yield Contribution(cid, "meta_ads", "advertisement", words or title, native_id=native or None,
                               author=author, published_at=date, source_url=url, source_link_kind="direct",
                               title=title, metadata=metadata)
        for card in meta_ads._cards(snapshot):
            card_body = card.get("body")
            card_words = _text(card_body.get("text") if isinstance(card_body, dict) else card_body)
            if not card_words or card_words == words:
                continue
            parent = f"meta_ads:{native}" if native else None
            cid = stable_id("meta_ads", "advertisement_card", None, url=url, text=card_words)
            yield Contribution(cid, "meta_ads", "advertisement_card", card_words, author=author,
                               published_at=date, source_url=url, source_link_kind="parent",
                               parent_id=parent, title=_text(card.get("title")), metadata=metadata)


DECODERS = {
    "amazon": _reviews,
    "arxiv": _papers,
    "dripstack": _dripstack,
    "grounding": _grounding,
    "meta_ads": _ads,
    "news_rss": _news,
    "perplexity": _perplexity,
    "techmeme": _techmeme,
}
