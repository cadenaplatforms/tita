"""Convert public native social objects into attributable archive contributions."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
from urllib.parse import urlsplit, urlunsplit

from tita_html import BodyText
from contributions import Contribution, stable_id


def obj(value):
    return value if isinstance(value, dict) else {}


def objects(value):
    return (item for item in value if isinstance(item, dict)) if isinstance(value, list) else ()


def identifier(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value).strip() or None
    return None


def published(value):
    if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}", value):
        return value
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdecimal()):
            timestamp = float(value)
            return datetime.fromtimestamp(timestamp / 1000 if timestamp > 1e11 else timestamp,
                                          timezone.utc).isoformat()
        if isinstance(value, str):
            return parsedate_to_datetime(value).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None


def public_url(url):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username and not parsed.password:
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    except ValueError:
        pass
    return None


def record(platform, native, text, *, author=None, date=None, url=None, parent=None, quote=None,
           repost=None, is_repost=False, thread=None, author_id=None, title=None, partial=False, score=None, metadata=None):
    """Relations use the same platform identity namespace as contributions."""
    native = identifier(native)
    url = public_url(url)
    author = author if isinstance(author, str) and author.strip() else None
    date = published(date)
    text = text if isinstance(text, str) else ""
    kind = "post"
    if parent:
        kind = "reply"
    if quote:
        kind = "quote_post"
    if repost or is_repost:
        kind = "repost"
        text = ""
    if not text.strip() and kind not in ("quote_post", "repost"):
        return None
    parent_id = f"{platform}:{parent}" if parent else None
    cid = stable_id(platform, kind, native, url=url, author=author, published_at=date,
                    text=text, parent_id=parent_id)
    meta = dict(metadata or {})
    for key, value in (("quoted_id", quote), ("reposted_id", repost), ("thread_id", thread)):
        if value:
            meta[key] = f"{platform}:{value}"
    if identifier(author_id):
        meta["author_id"] = str(author_id)
    return Contribution(cid, platform, kind, text, native_id=native, author=author, published_at=date,
                        source_url=url, source_link_kind="direct" if url else None, parent_id=parent_id,
                        partial=partial, title=title, metadata=meta,
                        score=score if isinstance(score, (float, int)) else None)


def x_record(row, users):
    native = identifier(row.get("id"))
    if not native or not re.fullmatch(r"[0-9]+", native):
        return None
    refs = {ref["type"]: identifier(ref["id"]) for ref in objects(row.get("referenced_tweets"))
            if ref.get("type") in ("quoted", "replied_to", "retweeted") and identifier(ref.get("id"))
            and str(ref["id"]).isdecimal()}
    account = users.get(str(row.get("author_id")), {})
    if account.get("protected"):
        return None
    handle = account.get("username")
    if not isinstance(handle, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,15}", handle):
        handle = None
    return record("x", native, obj(row.get("note_tweet")).get("text") or row.get("text"),
                  author=handle, author_id=row.get("author_id"), date=row.get("created_at"),
                  url=f"https://x.com/{handle or 'i'}/status/{native}",
                  parent=refs.get("replied_to"), quote=refs.get("quoted"), repost=refs.get("retweeted"),
                  is_repost=row.get("isRetweet") is True,
                  partial=row.get("truncated") is True and not obj(row.get("note_tweet")).get("text"),
                  thread=row.get("conversation_id"), score=obj(row.get("public_metrics")).get("like_count"))


def x_social(row):
    """Bird and Xquik expose native post shapes with nested status objects."""
    account = obj(row.get("author") or row.get("user"))
    if row.get("isProtected") or account.get("protected"):
        return
    quoted = obj(row.get("quotedTweet") or row.get("quoted_status"))
    reposted = obj(row.get("retweetedTweet") or row.get("retweeted_status"))
    handle = account.get("username") or account.get("screen_name") or row.get("author_handle")
    user_id = identifier(row.get("authorId") or account.get("id"))
    refs = list(objects(row.get("referenced_tweets")))
    for relation, target in (("quoted", quoted.get("id") or row.get("quotedStatusId")),
                             ("retweeted", reposted.get("id") or row.get("retweetedStatusId")),
                             ("replied_to", row.get("inReplyToStatusId") or row.get("in_reply_to_status_id_str"))):
        if target:
            refs.append({"type": relation, "id": target})
    post_id = identifier(row.get("id"))
    if not post_id:
        link = public_url(row.get("permanent_url") or row.get("url"))
        match = re.fullmatch(r"https?://(?:(?:www|mobile)\.)?(?:x|twitter)\.com/"
                             r"(?:i/web|[a-zA-Z0-9_]{1,15})/status(?:es)?/(\d+)/?", link or "")
        post_id = match[1] if match else None
    tweet = dict(id=post_id, truncated=row.get("truncated"), isRetweet=row.get("isRetweet"), author_id=user_id, created_at=row.get("createdAt") or row.get("created_at"),
                 conversation_id=row.get("conversationId"), referenced_tweets=refs,
                 text=row.get("sourceText") or row.get("full_text") or row.get("text"),
                 public_metrics={"like_count":row.get("likeCount")})
    entry = x_record(tweet, {str(user_id): {"username": handle}})
    if entry:
        yield entry
    for nested in (quoted, reposted):
        if nested:
            yield from x_social(nested)


def decode_x(event, payload, context):
    if event == "envelope":
        yield from x_social(dict(payload, likeCount=payload.get("likes")))
    elif event == "social":
        for row in objects(payload):
            yield from x_social(row)
    elif event == "v2":
        includes = obj(payload.get("includes"))
        users = {str(user.get("id")): user for user in objects(includes.get("users"))}
        for group in (payload.get("data"), includes.get("tweets")):
            for tweet in objects(group):
                if entry := x_record(tweet, users):
                    yield entry


def bsky_post(row):
    uri = identifier(row.get("uri"))
    native = obj(row.get("record") or row.get("value"))
    account = obj(row.get("author"))
    reply = obj(native.get("reply"))
    embed = obj(native.get("embed"))
    ref = obj(embed.get("record"))
    quote = ref.get("uri") or obj(ref.get("record")).get("uri")
    url = None
    if uri and (match := re.fullmatch(r"at://([^/]+)/app\.bsky\.feed\.post/([^/]+)", uri)):
        url = f"https://bsky.app/profile/{match[1]}/post/{match[2]}"
    entry = record("bluesky", uri, native.get("text"), author=account.get("handle"),
                   author_id=account.get("did"), date=native.get("createdAt"), url=url,
                   quote=quote, parent=obj(reply.get("parent")).get("uri"),
                   thread=obj(reply.get("root")).get("uri"), score=row.get("likeCount"))
    if entry:
        yield entry
    view = obj(obj(row.get("embed")).get("record"))
    if not view.get("uri"):
        view = obj(view.get("record"))
    if view.get("value"):
        yield from bsky_post(view)


def truth_post(row):
    if row.get("visibility") not in (None, "public", "unlisted"):
        return
    quoted = obj(row.get("quote"))
    reposted = obj(row.get("reblog"))
    account = obj(row.get("account"))
    html = row.get("content")
    body = BodyText()
    if isinstance(html, str):
        body.feed(html)
        body.close()
    entry = record("truthsocial", row.get("id"), "".join(body.parts),
                   author=account.get("acct") or account.get("username"), author_id=account.get("id"),
                   date=row.get("created_at"), url=row.get("url"), parent=row.get("in_reply_to_id"),
                   quote=quoted.get("id"), repost=reposted.get("id"), score=row.get("favourites_count"),
                   metadata={"source_html": html} if isinstance(html, str) else {})
    if entry:
        yield entry
    for nested in (quoted, reposted):
        if nested:
            yield from truth_post(nested)


def posts(decoder):
    def decode(event, payload, context):
        if event == "posts":
            for row in objects(payload):
                yield from decoder(row)
    return decode


def first(row, *keys):
    return next((row[k] for k in keys if row.get(k)), None)


def linkedin_identity(row, url):
    value = identifier(first(row, "urn", "id", "postId"))
    if value and (match := re.fullmatch(r"urn:li:(?:activity|share|ugcPost):(\d+)", value)):
        return match[1]
    if value:
        return value
    match = re.search(r"(?:activity-|urn:li:activity:)(\d+)", url or "")
    return match[1] if match else None


def linkedin_post(row, *, partial=False, author=None, parent=None, parent_url=None):
    url = public_url(first(row, "url", "postUrl", "post_url", "linkedinUrl", "link"))
    if url:
        parts = urlsplit(url)
        if (parts.hostname != "linkedin.com" and not parts.hostname.endswith(".linkedin.com")) or (
                parts.path.startswith(("/in/", "/company/")) or url == parent_url):
            url = None
    account = first(row, "author", "authorName", "author_name") or author
    name = first(account, "name", "full_name") if isinstance(account, dict) else account
    text = first(row, "description", "text", "content", "body", "headline", "title")
    original = obj(row.get("repost"))
    target = linkedin_identity(original, public_url(first(original, "linkedinUrl", "url")))
    if original:
        yield from linkedin_post(original)
    date = first(row, "datePublished", "date", "postedAt", "posted_at", "createdAt", "created_at")
    if isinstance(date, dict):
        date = date.get("date") or date.get("timestamp")
    native = linkedin_identity(row, None if parent else url)
    entry = record("linkedin", native, text, url=url, author=name, date=date,
                   author_id=first(obj(account), "publicIdentifier", "id"),
                   parent=parent, repost=target if not text else None, quote=target if text else None,
                   is_repost=bool(original and not text),
                   partial=partial, score=obj(row.get("engagement")).get("likes", row.get("likeCount")))
    if entry:
        if parent and not url and parent_url:
            entry.source_url, entry.source_link_kind = parent_url, "parent"
        yield entry
    parent_native = native or (entry.id.removeprefix("linkedin:") if entry else None)
    for group in (row.get("comments"), row.get("replies")):
        for child in objects(group):
            yield from linkedin_post(child, parent=parent_native, parent_url=url or parent_url)


def decode_linkedin(event, payload, context):
    for row in objects(payload):
        if event == "posts":
            yield from linkedin_post(row)
        elif event == "articles":
            yield from linkedin_post(row, partial=True, author=context.get("author"))
        elif event == "profile_posts":
            # A profile activity list includes other people's posts the profile
            # liked or reshared; its owner is not the author of these headlines.
            activity = str(row.get("activityType") or "").lower()
            if activity.startswith(("shared by ", "posted by ")):
                yield from linkedin_post(row, partial=True, author=context.get("author"))


def threads_post(row):
    account = first(row, "user", "author")
    if obj(account).get("is_private"):
        return
    name = first(account, "username", "handle", "full_name") if isinstance(account, dict) else account
    text = first(row, "text", "caption", "content")
    code = first(row, "code", "shortcode")
    native = first(row, "id", "pk") or code
    url = first(row, "url", "share_url") or (f"https://www.threads.net/post/{code}" if code else None)
    details = obj(row.get("text_post_app_info"))
    quoted = obj(details.get("quoted_post"))
    reposted = obj(details.get("share_info")).get("reposted_post")
    reposted = obj(reposted)
    entry = record("threads", native, text.get("text") if isinstance(text, dict) else text,
                   url=url, author=name, author_id=first(obj(account), "pk", "id"),
                   date=first(row, "taken_at", "create_time", "created_at", "published_at", "date"),
                   parent=first(row, "replied_to_post_id", "reply_to_id") or details.get("reply_to_post_id"),
                   quote=first(quoted, "id", "pk", "code") or row.get("quoted_post_id"),
                   repost=first(reposted, "id", "pk", "code"), score=row.get("like_count"))
    if entry:
        yield entry
    for nested in (quoted, reposted):
        if nested:
            yield from threads_post(nested)


def pinterest_post(row):
    account = first(row, "pinner", "creator", "user")
    name = first(account, "username", "full_name") if isinstance(account, dict) else account
    native = first(row, "id", "pin_id")
    url = f"https://www.pinterest.com/pin/{native}/" if native else None
    entry = record("pinterest", native, first(row, "description", "title"), url=url, author=name,
                   date=row.get("created_at"), title=row.get("title"), partial=not row.get("description"))
    if entry:
        yield entry


def decode_telegram(event, row, context):
    handle = row.get("channel_handle") or context.get("handle")
    channel_id = identifier(row.get("channel_id")) or identifier(handle)
    message = identifier(row.get("id"))
    native = f"{channel_id}/{message}" if channel_id and message else None
    parent = identifier(row.get("reply_to_message_id"))
    url = row.get("url") or (f"https://t.me/{handle}/{message}" if handle and message else None)
    entry = record("telegram", native, row.get("text"), author=row.get("author_name") or handle or context.get("name"),
                   date=first(row, "published_at", "date", "created_at"), url=url,
                   parent=f"{channel_id}/{parent}" if channel_id and parent else None,
                   score=row.get("reaction_count"))
    if entry:
        yield entry


def stocktwits_post(row):
    account = obj(row.get("user"))
    name = account.get("username")
    native = identifier(row.get("id"))
    url = f"https://stocktwits.com/{name}/message/{native}" if name and native else None
    entry = record("stocktwits", native, row.get("body"), author=name, author_id=account.get("id"),
                   date=row.get("created_at"), url=url, parent=obj(row.get("conversation")).get("parent_message_id"),
                   score=obj(row.get("likes")).get("total"))
    if entry:
        yield entry


def decode_xiaohongshu(event, row, context):
    native = identifier(row.get("id"))
    title = first(row, "title", "displayTitle")
    url = f"https://www.xiaohongshu.com/explore/{native}" if native else None
    entry = record("xiaohongshu", native, first(row, "desc", "displayDesc") or title,
                   title=title, author=row.get("nickname"), author_id=row.get("userId"),
                   url=url, date=row.get("time"), partial=not row.get("desc"))
    if entry:
        yield entry


DECODERS = {
    "x": decode_x,
    "bluesky": posts(bsky_post),
    "truthsocial": posts(truth_post),
    "linkedin": decode_linkedin,
    "threads": posts(threads_post),
    "pinterest": posts(pinterest_post),
    "telegram": decode_telegram,
    "stocktwits": posts(stocktwits_post),
    "xiaohongshu": decode_xiaohongshu,
}
