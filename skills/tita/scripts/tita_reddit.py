"""Read public Reddit objects before the inherited parser selects or shortens them."""
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urlsplit

from lib import reddit_refs, reddit_shreddit

from contributions import Contribution, stable_id


def _public_url(value):
    if not isinstance(value, str):
        return None
    if value.startswith("/") and not value.startswith("//"):
        value = "https://www.reddit.com" + value
    if reddit_refs.canonical_thread_url(value) is None:
        return None
    return urlsplit(value)._replace(query="", fragment="").geturl()


def _date(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.date().isoformat() if len(value) == 10 else parsed.isoformat()
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _record(row, *, post=False, parent=None, parent_url=None, partial=False):
    url = _public_url(row.get("permalink") or row.get("url"))
    raw_id = row.get("id") or row.get("name") or row.get("reddit_id")
    ref = reddit_refs.canonical_thread_url(url)
    link_kind = "direct" if url else ("parent" if parent_url else None)
    if post:
        raw_id = raw_id or (ref.post_id if ref else None)
    elif url:
        comment_id = reddit_refs.comment_key({"permalink": url})
        if comment_id:
            raw_id = raw_id or comment_id
        else:
            link_kind = "parent"
    prefix = "t3_" if post else "t1_"
    native = prefix + str(raw_id).removeprefix(prefix).lower() if raw_id else None
    depth = row.get("depth")
    nested = isinstance(depth, (int, float)) and depth > 0
    if nested and str(parent).startswith("t3_"):
        parent = None
    parent = row.get("parent_id") or parent
    parent_id = f"reddit:{parent}" if parent else None
    author = row.get("author")
    if isinstance(author, dict):
        author = author.get("name") or author.get("username")
    if not isinstance(author, str) or author in ("", "[deleted]", "[removed]"):
        author = None
    published = _date(row.get("created_utc") or row.get("created_at") or row.get("date"))
    title = row.get("title") if post else None
    text = (row.get("selftext") or title) if post else row.get("body")
    if not isinstance(text, str) or not text.strip() or text in ("[deleted]", "[removed]"):
        return None
    kind = "post" if post else ("reply" if str(parent).startswith("t1_") or nested else "comment")
    cid = stable_id("reddit", kind, native, url=url, parent_id=parent_id, text=text, author=author, published_at=published)
    raw_score = row.get("score", row.get("ups", row.get("votes")))
    return Contribution(cid, "reddit", kind, text, native_id=native, author=author,
                        published_at=published, source_url=url or parent_url,
                        source_link_kind=link_kind,
                        parent_id=parent_id, title=title, partial=partial,
                        score=raw_score if isinstance(raw_score, (float, int)) else None)


def _comments(nodes, parent, url):
    if not isinstance(nodes, list):
        return
    thread = reddit_refs.canonical_thread_url(url)
    stack = [(node, parent, url) for node in reversed(nodes)]
    while stack:
        node, parent, parent_url = stack.pop()
        if not isinstance(node, dict) or node.get("kind") not in (None, "t1"):
            continue
        row = node.get("data", node)
        if not isinstance(row, dict):
            continue
        record = _record(row, parent=parent, parent_url=parent_url)
        if record:
            if thread:
                record.metadata["thread_id"] = f"reddit:t3_{thread.post_id}"
            yield record
        native = row.get("name") or row.get("id")
        next_parent = f"t1_{str(native).removeprefix('t1_')}" if native else None
        replies = row.get("replies")
        if isinstance(replies, dict):
            replies = (replies.get("data") or {}).get("children")
        if isinstance(replies, list):
            stack.extend((child, next_parent, _public_url(row.get("permalink")) or parent_url)
                         for child in reversed(replies))


class _BodyText(HTMLParser):
    """Render the visible text while preserving Reddit paragraph and line breaks."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.separator = ""

    def handle_data(self, data):
        if self.separator and data.isspace():
            return
        if self.parts and self.separator:
            self.parts.append(self.separator)
        self.separator = ""
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("p", "div", "blockquote", "pre", "li"):
            self.separator = "\n\n"


def _html_comments(html, context):
    starts = reddit_shreddit._index_body_divs(html)
    for match in reddit_shreddit._COMMENT_START.finditer(html):
        tag = match.group(0)
        attr = lambda name: reddit_shreddit._attr(tag, name)
        native = attr("thingId")
        fragment = reddit_shreddit._body_for(html, native, starts, original_html=True)
        body = _BodyText()
        body.feed(fragment)
        body.close()
        depth = attr("depth")
        parent = attr("parentId") or (context["parent"] if depth == "0" else None)
        score = attr("score")
        row = dict(id=native, body="".join(body.parts), author=attr("author"),
                   parent_id=parent, created_at=attr("created"), permalink=attr("permalink"),
                   depth=int(depth) if depth.isdecimal() else None,
                   score=int(score) if score.lstrip("-").isdecimal() else None)
        record = _record(row, parent_url=context["parent_url"])
        if record:
            record.metadata["source_html"] = fragment
            record.metadata["thread_id"] = f"reddit:{context['parent']}"
            yield record


def decode(event, payload, context):
    if event == "thread":
        if not isinstance(payload, list) or not payload:
            return
        roots = (payload[0].get("data") or {}).get("children") or []
        if not roots:
            return
        post = roots[0].get("data") or {}
        root = _record(post, post=True)
        if root:
            yield root
        if len(payload) > 1 and isinstance(payload[1], dict):
            nodes = (payload[1].get("data") or {}).get("children") or []
            yield from _comments(nodes, root.native_id if root else None, _public_url(post.get("permalink")))
    elif event == "session_search_comment":
        thread = f"t3_{payload['post_id']}"
        url = f"https://www.reddit.com/r/{payload['subreddit']}/comments/{payload['post_id']}/"
        post = _record(dict(title=payload["title"], date=payload["post_date"], id=thread,
                            permalink=url), post=True, partial=True)
        if post:
            yield post
        fragment = payload["source_html"]
        body = _BodyText()
        body.feed(fragment)
        body.close()
        comment = _record(dict(id=payload["comment_id"], body="".join(body.parts),
                               created_utc=payload["comment_created_utc"], score=payload["comment_score"],
                               permalink=payload["permalink"]), parent_url=url, partial=True)
        if comment:
            comment.metadata.update(thread_id=f"reddit:{thread}", source_html=fragment)
            yield comment
    elif event == "search_excerpt":
        row = {"id": context["post_id"], "title": payload.get("title"),
               "selftext": payload.get("snippet"), "url": payload.get("url"), "date": payload.get("date")}
        record = _record(row, post=True, partial=True)
        if record:
            record.metadata["source"] = "search result"
            yield record
    elif event == "shreddit":
        yield from _html_comments(payload, context)
    elif event == "posts":
        for row in payload:
            if isinstance(row, dict):
                yield from decode("post", row, context)
    elif event == "post":
        record = _record(payload, post=True, partial=context.get("partial", False))
        if record:
            yield record
    elif event == "comments":
        url = _public_url(context.get("parent_url"))
        thread = reddit_refs.canonical_thread_url(url) if url else None
        parent = context.get("parent") or (f"t3_{thread.post_id}" if thread else None)
        yield from _comments(payload, parent, url)
