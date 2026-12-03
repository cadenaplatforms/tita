"""Public contributions from Hacker News and developer community APIs."""
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

from lib import dates, github as github_api, juejin as juejin_api, v2ex as v2ex_api
from contributions import Contribution, stable_id


class _VisibleText(HTMLParser):
    """Keep inline spacing and the paragraph and line breaks in rendered comments."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.paragraph = False

    def handle_data(self, data):
        if self.paragraph and not data.strip():
            return
        if self.paragraph and self.parts:
            self.parts.append("\n\n")
        self.paragraph = False
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")
        elif tag in ("p", "div", "li", "pre", "blockquote"):
            self.paragraph = True

    def handle_endtag(self, tag):
        if tag in ("p", "div", "li", "pre", "blockquote"):
            self.paragraph = True


def _record(platform, kind, native, text, *, url=None, parent_url=None, author=None, date=None,
            title=None, parent=None, thread=None, score=None, partial=False, html=False,
            author_id=None, namespace=None, identity=None, is_bot=False, context_only=False):
    if not isinstance(text, str) or (not text.strip() and kind != "repost"):
        return
    metadata = {}
    if is_bot:
        metadata["is_bot"] = True
    if context_only:
        metadata.update(context_only=True, context_reason="A submitted link title does not establish its submitter's viewpoint.")
    if html:
        metadata["source_html"] = text
        parser = _VisibleText()
        parser.feed(text)
        parser.close()
        text = "".join(parser.parts)
        if not text.strip():
            return
    if thread:
        metadata["thread_id"] = thread
    if author_id:
        metadata["author_id"] = str(author_id)
    parsed = dates.parse_date(date)
    published = parsed.isoformat() if parsed else None
    native = str(native) if native is not None else None
    identity = identity or (f"{namespace}-{native}" if native and namespace else native)
    cid = stable_id(platform, kind, identity, url=url or parent_url, author=author,
                    published_at=published, text=text, parent_id=parent)
    yield Contribution(cid, platform, kind, text, native_id=native, author=author, published_at=published,
                       source_url=url or parent_url, source_link_kind="direct" if url else ("parent" if parent_url else None),
                       parent_id=parent, title=title, partial=partial, metadata=metadata,
                       score=score if isinstance(score, (int, float)) else None)


def _rows(rows):
    if isinstance(rows, list):
        yield from (row for row in rows if isinstance(row, dict))


def _hn_url(native):
    return f"https://news.ycombinator.com/item?id={native}" if native else None


def hackernews(event, payload, context):
    if event == "stories":
        for row in _rows(payload):
            native = row.get("objectID")
            body = row.get("story_text")
            title = row.get("title")
            yield from _record("hackernews", "post", native, body or title, html=bool(body),
                               url=_hn_url(native), author=row.get("author"), title=title,
                               context_only=bool(row.get("url") and not body),
                               date=row.get("created_at") or row.get("created_at_i"), score=row.get("points"))
    elif event == "thread":
        root = context["thread"]
        thread = f"hackernews:{root}"
        # The items endpoint may include a fuller version of the submission.
        yield from hackernews("stories", [dict(payload, objectID=root, story_text=payload.get("text"))], {})
        stack = [(row, root) for row in _rows(payload.get("children"))]
        while stack:
            row, parent = stack.pop()
            native = row.get("id")
            parent = row.get("parent_id") or parent
            if not row.get("deleted") and not row.get("dead"):
                yield from _record("hackernews", "comment" if str(parent) == str(root) else "reply",
                                   native, row.get("text"), html=True, author=row.get("author"),
                                   date=row.get("created_at") or row.get("created_at_i"), score=row.get("points"),
                                   url=_hn_url(native), parent_url=_hn_url(parent or root), thread=thread,
                                   parent=f"hackernews:{parent}" if parent else None)
            stack.extend((child, native) for child in _rows(row.get("children")))



_ISSUE_PATH = re.compile(r"/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+)/?$")


def _public_url(url, host):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.lower() != host:
        return None
    return parts._replace(query="").geturl()


def _github_issue(url):
    parts = urlsplit(_public_url(url, "github.com") or "")
    match = _ISSUE_PATH.fullmatch(parts.path)
    if parts.netloc.lower() == "github.com" and parts.scheme == "https" and match:
        return f"{match[1].lower()}#{match[2]}"
    return None


def github(event, payload, context):
    if event == "issues":
        for row in _rows(payload):
            url = _public_url(row.get("html_url"), "github.com")
            key = _github_issue(url)
            if not key:
                continue
            user = row.get("user") or {}
            title = row.get("title")
            yield from _record("github", "post", row.get("id"), row.get("body") or title, title=title,
                               url=url, author=user.get("login"), author_id=user.get("id"), is_bot=github_api._is_bot_user(user),
                               date=row.get("created_at"), score=(row.get("reactions") or {}).get("total_count"),
                               identity=key)
    elif event == "comment":
        url = _public_url(context["issue_url"], "github.com")
        key = _github_issue(url)
        if not key:
            return
        thread = f"github:{key}"
        link = _public_url(payload.get("html_url"), "github.com")
        fragment = urlsplit(link or "").fragment
        anchor = re.fullmatch(r"issuecomment-(\d+)", fragment)
        native = payload.get("id") or (anchor[1] if anchor else None)
        direct = link if anchor and str(native) == anchor[1] and _github_issue(link) == key else None
        user = payload.get("user") or {}
        yield from _record("github", "comment", native, payload.get("body"),
                           is_bot=github_api._is_bot_user(user), url=direct, parent_url=url,
                           author=user.get("login"), author_id=user.get("id"), date=payload.get("created_at"),
                           parent=thread, thread=thread, namespace="comment",
                           score=(payload.get("reactions") or {}).get("total_count"))
    elif event == "release":
        user = payload.get("author") or {}
        yield from _record("github", "post", payload.get("id"), payload.get("body"),
                           url=_public_url(payload.get("html_url"), "github.com"), author=user.get("login"), author_id=user.get("id"),
                           date=payload.get("published_at"), namespace="release", title=payload.get("name"))



def devto(event, payload, context):
    if event == "articles":
        for row in _rows(payload):
            user = row.get("user") or {}
            full = row.get("body_markdown") or row.get("body_html")
            yield from _record("devto", "post", row.get("id"), full or row.get("description") or row.get("title"),
                               html=bool(full and not row.get("body_markdown")), title=row.get("title"),
                               author=user.get("username") or user.get("name"), author_id=user.get("user_id"),
                               url=_public_url(row.get("url"), "dev.to"), date=row.get("published_at"), namespace="article", partial=not full)
    elif event == "comments":
        thread = f"devto:article-{context['article_id']}"
        stack = [(row, thread, _public_url(context.get("article_url"), "dev.to")) for row in _rows(payload)]
        while stack:
            row, parent, parent_url = stack.pop()
            user = row.get("user") or {}
            native = row.get("id_code")
            username = user.get("username")
            url = f"https://dev.to/{username}/comment/{native}" if username and native else None
            record = next(_record("devto", "comment" if parent == thread else "reply",
                                  native, row.get("body_html"), html=True, author=username or user.get("name"),
                                  author_id=user.get("user_id"), date=row.get("created_at"), url=url,
                                  parent_url=parent_url, parent=parent, thread=thread, namespace="comment"), None)
            if record:
                yield record
            child_parent = record.id if record else (f"devto:comment-{native}" if native else None)
            stack.extend((child, child_parent, url or parent_url) for child in _rows(row.get("children")))



def v2ex(event, payload, context):
    if event == "topic":
        native = payload["id"]
        member = payload.get("member")
        username = member.get("username") if isinstance(member, dict) else member
        title = payload.get("title")
        yield from _record("v2ex", "post", native, payload.get("content") or title, namespace="topic",
                           url=v2ex_api.TOPIC_URL.format(id=native), author=username, title=title,
                           date=payload.get("created"))
    elif event == "replies":
        topic = context["topic_id"]
        thread = f"v2ex:topic-{topic}"
        for row in _rows(payload):
            user = row.get("member") or {}
            yield from _record("v2ex", "reply", row.get("id"), row.get("content"), namespace="reply",
                               author=user.get("username"), author_id=user.get("id"), date=row.get("created"),
                               parent=thread, thread=thread, parent_url=v2ex_api.TOPIC_URL.format(id=topic))



def juejin(event, payload, context):
    if event == "articles":
        for row in _rows(payload):
            info = row["article_info"]
            native = row.get("article_id") or info.get("article_id")
            user = row.get("author_user_info") or {}
            title = info.get("title")
            yield from _record("juejin", "post", native, info.get("brief_content") or title, namespace="article",
                               partial=True, title=title, url=juejin_api.ARTICLE_URL.format(id=native) if native else None,
                               author=user.get("user_name"), author_id=user.get("user_id") or info.get("user_id"),
                               date=info.get("ctime"), score=info.get("digg_count"))
    elif event == "comments":
        article = context["article_id"]
        thread = f"juejin:article-{article}"
        url = juejin_api.ARTICLE_URL.format(id=article)
        for row in _rows(payload):
            info = row.get("comment_info") or {}
            user = row.get("user_info") or {}
            native = info.get("comment_id") or row.get("comment_id")
            comment = next(_record("juejin", "comment", native, info.get("comment_content"), namespace="comment",
                                   author=user.get("user_name"), author_id=user.get("user_id") or info.get("user_id"),
                                   date=info.get("ctime"), parent=thread, thread=thread, parent_url=url,
                                   score=info.get("digg_count"), is_bot=bool(juejin_api._int(info.get("bot_id")))), None)
            if comment:
                yield comment
            for child in _rows(row.get("reply_infos")):
                reply = child.get("reply_info") or {}
                speaker = child.get("user_info") or {}
                parent_reply = reply.get("reply_to_reply_id")
                parent_comment = reply.get("reply_to_comment_id") or native
                if parent_reply and str(parent_reply) != "0":
                    parent = f"juejin:reply-{parent_reply}"
                elif parent_comment and str(parent_comment) != "0":
                    parent = f"juejin:comment-{parent_comment}"
                else:
                    parent = comment.id if comment else None
                yield from _record("juejin", "reply", reply.get("reply_id") or child.get("reply_id"),
                                   reply.get("reply_content"), namespace="reply", author=speaker.get("user_name"),
                                   author_id=speaker.get("user_id") or reply.get("user_id"), date=reply.get("ctime"),
                                   parent=parent, thread=thread, parent_url=url, score=reply.get("digg_count"),
                                   is_bot=bool(juejin_api._int(reply.get("bot_id"))))



def digg(event, payload, context):
    # Digg groups links under a generated story. Only the underlying source
    # post carries the speaker's words; the cluster is not a reply parent.
    if event != "posts":
        return
    for row in _rows(payload):
        if row.get("kind") not in (None, "x"):
            continue
        url = row.get("xUrl")
        if not isinstance(url, str):
            continue
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or parts.netloc.lower() not in {
            "x.com", "twitter.com", "www.x.com", "www.twitter.com", "mobile.twitter.com",
        }:
            continue
        match = re.fullmatch(r"/(?:[\w]+|i/web)/status(?:es)?/(\d+)/?", parts.path)
        if not match:
            continue
        native = match[1]
        if row.get("post_x_id") and str(row["post_x_id"]) != native:
            continue
        user = row.get("author") or {}
        kind = {"reply": "reply", "retweet": "repost", "repost": "repost",
                "quote": "quote_post", "quote_tweet": "quote_post"}.get(row.get("post_type"), "post")
        text = "" if kind == "repost" else row.get("body")
        for record in _record("x", kind, native, text, author=user.get("username"), date=row.get("posted_at"),
                              url=f"https://x.com{parts.path.rstrip('/')}"):
            record.metadata.update(retrieved_via="digg", digg_cluster_id=context["cluster"])
            yield record


DECODERS = {"hackernews": hackernews, "github": github, "devto": devto, "v2ex": v2ex,
            "juejin": juejin, "digg": digg}

