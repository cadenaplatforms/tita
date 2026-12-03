"""Archive video publications and audience conversations before display selection."""
from datetime import datetime, timezone
from functools import partial
from html import unescape
import re
from urllib.parse import quote

from lib import source_capture, youtube_yt
from lib.shortform_oss import normalize_post_url
from contributions import Contribution, stable_id


def _str(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value) or None
    return None


def _object(value):
    return value if isinstance(value, dict) else {}


def _date(value):
    try:
        if isinstance(value, str):
            if len(value) == 8 and value.isdecimal():
                return datetime.strptime(value, "%Y%m%d").date().isoformat()
            if not value.isdecimal():
                datetime.fromisoformat(value)
                return value
        return datetime.fromtimestamp(int(value), timezone.utc).isoformat()
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def _thread(platform, row, url):
    url = url or row.get("webpage_url") or row.get("share_url") or row.get("url")
    native = _str(row.get("aweme_id") or row.get("pk") or row.get("id"))
    if platform == "youtube":
        native = native or _str(row.get("videoId") or row.get("video_id"))
        if not youtube_yt._is_valid_video_id(native):
            return None, None, None
        return f"youtube:video/{native}", native, youtube_yt._youtube_watch_url(native)
    url = normalize_post_url(platform, url) if isinstance(url, str) else None
    code = _str(row.get("shortcode") or row.get("code"))
    if url:
        code = url.rstrip("/").rsplit("/", 1)[-1]
    elif platform == "tiktok":
        owner = row.get("author")
        handle = _str(_object(owner).get("unique_id")) if isinstance(owner, dict) else _str(owner)
        if handle and native:
            url = normalize_post_url(platform, f"https://www.tiktok.com/@{handle}/video/{native}")
    elif code:
        url = f"https://www.instagram.com/reel/{quote(code, safe='')}/"
    key = code or native
    return (f"{platform}:video/{key}" if key else None, native or code, url)


def _caption(platform, row, context):
    thread, native, url = _thread(platform, row, context.get("url"))
    title = _str(row.get("title"))
    caption = row.get("caption") or row.get("desc") or row.get("description") or title
    text = _object(caption).get("text") if isinstance(caption, dict) else caption
    text, translation = _words(_object(caption) or row, text)
    if not thread or not isinstance(text, str) or not text.strip():
        return
    owner = (row.get("owner") or row.get("user") or row.get("author") or row.get("channel")
             or row.get("uploader") or row.get("channel_name") or context.get("publisher"))
    info = _object(owner)
    author = _str(info.get("username") or info.get("unique_id") or info.get("handle") or info.get("title") or owner)
    meta = _metadata(info.get("pk") or info.get("id") or info.get("uid") or row.get("channel_id") or row.get("uploader_id"))
    published = (row.get("timestamp") or row.get("taken_at") or row.get("create_time") or row.get("upload_date")
                 or row.get("date") or row.get("published_at") or row.get("publishedTime"))
    if translation:
        meta["translation"] = translation
    if not _date(published) and _str(published or row.get("publishedTimeText")):
        meta["source_date"] = _str(published or row.get("publishedTimeText"))
    yield Contribution(thread, platform, "caption", text, native_id=native, author=author,
                       published_at=_date(published), source_url=url, title=title,
                       source_link_kind="direct" if url else None,
                       metadata=meta, partial=bool(context.get("partial") or row.get("partial") or caption == title))


def _words(row, text):
    original = row.get("original_text")
    translation = row.get("translated_text") or (text if original and text != original else None)
    return original or (None if row.get("is_translated") is True else text), _str(translation)


def _metadata(author_id):
    return {"author_id": str(author_id)} if _str(author_id) else {}


def _edge_nodes(group):
    edges = group.get("edges") if isinstance(group, dict) else None
    if not isinstance(edges, list):
        return []
    return [edge["node"] for edge in edges if isinstance(edge, dict) and isinstance(edge.get("node"), dict)]


def _incomplete(platform, count, received):
    if isinstance(count, int) and count > received:
        source_capture.emit(platform, "gap", "Only some of the reported comments or replies were retrieved.")


def _comments(platform, rows, context):
    thread, _, url = _thread(platform, context, context.get("url"))
    stack = [(row, thread) for row in reversed(rows)] if isinstance(rows, list) else []
    while stack:
        row, parent_id = stack.pop()
        if not isinstance(row, dict):
            continue
        native = _str(row.get("cid") or row.get("pk") or row.get("commentId") or row.get("id"))
        named_parent = next((_str(row.get(k)) for k in ("reply_to_reply_id", "reply_id", "parent_comment_id", "parent", "parentId")
                             if _str(row.get(k)) not in (None, "0", "root")), None)
        if named_parent:
            parent_id = f"{platform}:comment/{named_parent}"
        kind = "reply" if parent_id != thread else "comment"
        account = row.get("user") or row.get("author") or row.get("owner")
        user = _object(account)
        author = _str(user.get("username") or user.get("unique_id") or user.get("nickname")
                      or user.get("handle") or user.get("name") or account or row.get("author_name"))
        text, translation = _words(row, row.get("text") or row.get("body") or row.get("content"))
        published = _date(row.get("timestamp") or row.get("created_at") or row.get("create_time")
                          or row.get("published_at") or row.get("date") or row.get("publishedTime"))
        cid = stable_id(platform, kind, f"comment/{native}" if native else None,
                        url=url, parent_id=parent_id, author=author, published_at=published, text=text)
        if isinstance(text, str) and text.strip():
            meta = _metadata(user.get("pk") or user.get("id") or user.get("uid") or row.get("author_id")
                             or user.get("channelId"))
            is_uploader = youtube_yt._sc_comment_is_uploader(row) if platform == "youtube" else None
            if is_uploader is None and context.get("channel_id") and row.get("author_id"):
                is_uploader = str(row["author_id"]) == str(context["channel_id"])
            handle = user.get("unique_id") or user.get("username")
            if is_uploader is None and isinstance(handle, str) and context.get("creator"):
                is_uploader = handle.lstrip("@").casefold() == context["creator"].lstrip("@").casefold()
            if isinstance(is_uploader, bool):
                meta["is_uploader"] = is_uploader
            if translation:
                meta["translation"] = translation
            if not published:
                source_date = _str(row.get("publishedTimeText") or row.get("_time_text") or row.get("date"))
                if source_date:
                    meta["source_date"] = source_date
            engagement = _object(row.get("engagement"))
            score = next((v for v in (row.get("like_count"), row.get("comment_like_count"), row.get("digg_count"),
                                      row.get("likes"), engagement.get("likes")) if isinstance(v, (int, float))), None)
            meta["thread_id"] = thread
            direct = f"{url}&lc={quote(native, safe='')}" if platform == "youtube" and url and native else None
            yield Contribution(cid, platform, kind, text, native_id=native, author=author,
                               published_at=published, source_url=direct or url,
                               source_link_kind="direct" if direct else ("parent" if url else None), parent_id=parent_id,
                               metadata=meta, score=score, partial=row.get("partial") is True)
        children = _edge_nodes(_object(row.get("edge_threaded_comments")))
        _incomplete(platform, _object(row.get("edge_threaded_comments")).get("count"), len(children))
        child_count = len(children)
        stack.extend((child, cid) for child in reversed(children))
        for field in ("preview_child_comments", "child_comments", "reply_comment", "replies"):
            children = row.get(field)
            if isinstance(children, list):
                child_count += len(children)
                stack.extend((child, cid) for child in reversed(children))
        _incomplete(platform, row.get("child_comment_count") or row.get("reply_comment_total"), child_count)


def _vtt_segments(track):
    # A VTT cue's payload may contain multiple lines, repeated words or voice tags.
    for block in re.split(r"(?:\r?\n){2,}", track):
        lines = block.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if "-->" not in line:
                continue
            cue = "".join(lines[index + 1:]).rstrip("\r\n")
            voice = re.fullmatch(r"<v(?:\.[^\s>]*)? ([^>]+)>(.*?)(?:</v>)?", cue, re.DOTALL)
            text = unescape(re.sub(r"<[^>]+>", "", cue))
            yield {"text": text, "source_cue": cue, "start": line.split("-->")[0].strip(),
                   "speaker": unescape(voice[1]) if voice and "<v " not in voice[2] else None}
            break


def _transcripts(platform, payload, context):
    thread, native, url = _thread(platform, context, context.get("url"))
    if not thread:
        return
    segments = payload if isinstance(payload, list) else [payload]
    if isinstance(payload, str) and payload.lstrip().startswith("WEBVTT"):
        segments = _vtt_segments(payload)
    for index, segment in enumerate(segments):
        fields = _object(segment)
        translated = context.get("translated") or fields.get("is_translated") is True
        original = fields.get("original_text")
        body = fields.get("text") if isinstance(segment, dict) else segment
        text = original or (None if translated else body)
        if not isinstance(text, str) or not text.strip():
            if translated and body:
                source_capture.emit(platform, "gap", "A translated transcript had no source-language text.")
            continue
        speaker = _str(fields.get("speaker"))
        meta = {"thread_id": thread, "video_id": native}
        for key in ("startMs", "endMs", "start", "end", "source_cue"):
            if isinstance(fields.get(key), (int, float, str)):
                meta[key] = fields[key]
        language = _str(fields.get("language") or context.get("language"))
        if language:
            meta["language"] = language
        publisher = _str(context.get("publisher"))
        if publisher:
            meta["publisher"] = publisher
        translation = fields.get("translated_text") or (body if original and body != original else None)
        if isinstance(translation, str):
            meta["translation"] = translation
        # A segment number is a last resort when no native timing is available.
        offset = meta.get("startMs", meta.get("start", index))
        cid = stable_id(platform, "transcript", None, url=url, author=speaker,
                        parent_id=thread, text=[offset, text])
        yield Contribution(cid, platform, "transcript", text, author=speaker, partial=True,
                           parent_id=thread, published_at=_date(context.get("date")), source_url=url,
                           source_link_kind="parent" if url else None, metadata=meta)


def decode(platform, event, payload, context):
    if event == "videos" and isinstance(payload, list):
        for row in payload:
            if isinstance(row, dict):
                yield from _caption(platform, row, context)
                for field in ("preview_comments", "comments"):
                    if isinstance(row.get(field), list):
                        yield from _comments(platform, row[field], row)
    elif event == "transcript":
        yield from _transcripts(platform, payload, context)
    elif event == "comment_edges" and isinstance(payload, dict):
        nodes = _edge_nodes(payload)
        _incomplete(platform, payload.get("count"), len(nodes))
        yield from _comments(platform, nodes, context)
    elif event == "comments":
        if context.get("more") in (True, "1"):
            source_capture.emit(platform, "gap", "Additional comment pages were available but were not retrieved.")
        if isinstance(payload, list):
            _incomplete(platform, context.get("total"), len(payload))
        yield from _comments(platform, payload, context)


DECODERS = {platform: partial(decode, platform) for platform in ("instagram", "tiktok", "youtube")}
