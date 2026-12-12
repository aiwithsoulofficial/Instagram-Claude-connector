"""
Instagram and Facebook Page connector for Claude (remote MCP server).

A template from AI with Soul (aiwithsoul.com.au). MIT licence.

Talks to Instagram only through Meta's official Graph API, using a Facebook
Page access token for the Page linked to the Instagram account.

Served at /<MCP_SECRET>/mcp. Anything else gets a 404.

Environment variables (required):
  IG_ACCESS_TOKEN   Page access token for the Facebook Page linked to Instagram
  MCP_SECRET        Long random string (32+ characters); it is the password inside the connector URL

Optional:
  IG_USER_ID        Instagram account ID. Found automatically from the token if not set.
  ALLOW_SENDING     "true" to let the two reply tools actually send. Anything
                    else (the default) means they return the draft unsent.
  ALLOW_PUBLISHING  "true" to let publish_post put a prepared post live. Anything
                    else (the default) means nothing is published.
  GRAPH_API_VERSION Defaults to v23.0
"""

from __future__ import annotations

import hmac
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

GRAPH_VERSION = os.environ.get("GRAPH_API_VERSION", "v23.0")
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
SEND = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)


class GraphError(Exception):
    pass


def _token() -> str:
    token = os.environ.get("IG_ACCESS_TOKEN", "")
    if not token:
        raise GraphError("IG_ACCESS_TOKEN is not set on the server.")
    return token


_ig_id_cache: str | None = None


async def _ig_id() -> str:
    """The Instagram account ID: from IG_USER_ID if set, otherwise looked up from the Page token."""
    global _ig_id_cache
    if _ig_id_cache:
        return _ig_id_cache
    uid = os.environ.get("IG_USER_ID", "").strip()
    if not uid:
        me = await graph("GET", "me", {"fields": "instagram_business_account"})
        uid = (me.get("instagram_business_account") or {}).get("id", "")
        if not uid:
            raise GraphError(
                "No Instagram account is linked to this Facebook Page. In the Instagram app, switch to a "
                "professional account and link it to the Page, then try again."
            )
    _ig_id_cache = uid
    return uid


def _sending_allowed() -> bool:
    return os.environ.get("ALLOW_SENDING", "").strip().lower() == "true"


def _scrub(text: str) -> str:
    """Never let a token leak into an error message."""
    token = os.environ.get("IG_ACCESS_TOKEN", "")
    if token:
        text = text.replace(token, "[token]")
    return re.sub(r"access_token=[^&\s]+", "access_token=[token]", text)


# A transport can be injected by tests; production uses the real network.
_transport: httpx.AsyncBaseTransport | None = None


async def graph(method: str, path: str, params: dict | None = None, json: dict | None = None) -> dict:
    """Call the Graph API. The token goes in a header, never in a URL or log."""
    headers = {"Authorization": f"Bearer {_token()}"}
    try:
        async with httpx.AsyncClient(timeout=30.0, transport=_transport) as client:
            resp = await client.request(
                method, f"{GRAPH_BASE}/{path.lstrip('/')}", params=params, json=json, headers=headers
            )
    except httpx.HTTPError as exc:
        raise GraphError(_scrub(f"Could not reach Instagram: {exc}")) from None
    try:
        data = resp.json()
    except ValueError:
        raise GraphError(f"Instagram returned a non-JSON response (HTTP {resp.status_code}).") from None
    if isinstance(data, dict) and "error" in data:
        err = data["error"]
        msg = err.get("message", "Unknown error")
        code = err.get("code")
        hint = ""
        if code == 190:
            hint = " The access token has expired or been revoked - generate a new one and update IG_ACCESS_TOKEN on Render."
        elif code in (10, 200) or "permission" in msg.lower():
            hint = " The Meta app is missing a permission for this, or it needs Meta App Review."
        elif code in (4, 17, 32, 613):
            hint = " Instagram rate limit - wait a while and try again."
        raise GraphError(_scrub(f"Instagram error (code {code}): {msg}.{hint}"))
    return data


_page_id_cache: str | None = None


async def _page_id() -> str:
    """With a Page token, /me IS the Page. Fixes the upstream DM bug that looked up /me/accounts."""
    global _page_id_cache
    if not _page_id_cache:
        me = await graph("GET", "me", {"fields": "id,name"})
        _page_id_cache = me["id"]
    return _page_id_cache


_username_cache: str | None = None


async def _own_username() -> str:
    global _username_cache
    if not _username_cache:
        prof = await graph("GET", (await _ig_id()), {"fields": "username"})
        _username_cache = prof.get("username", "")
    return _username_cache


mcp = FastMCP(
    name="Instagram",
    instructions=(
        "Tools for the owner's Instagram account and Facebook Page (Facebook tools start with fb_). "
        "Reading is always fine. "
        "The reply tools post publicly or message a real person as the account: "
        "only call them after the account owner has approved the exact wording in this conversation. "
        "Posting is two steps: prepare_post gets a post ready without publishing; show the account owner the "
        "caption and media; call publish_post only after they say yes to that exact post. "
        "Facebook Page posts publish in one step, so show the account owner the exact post before calling fb_publish_post."
    ),
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------- Account ----------

@mcp.tool(annotations=READ)
async def get_profile() -> dict:
    """Instagram profile for the account: username, name, bio, website, follower, following and post counts."""
    return await graph(
        "GET",
        (await _ig_id()),
        {"fields": "id,username,name,biography,website,followers_count,follows_count,media_count"},
    )


@mcp.tool(annotations=READ)
async def get_account_insights(days: int = 7) -> dict:
    """Account totals over the last `days` days (1-30): reach, accounts engaged, total interactions,
    profile views, website taps, follows and unfollows."""
    days = max(1, min(int(days), 30))
    until = datetime.now(timezone.utc)
    since = until - timedelta(days=days)
    metrics = "reach,accounts_engaged,total_interactions,profile_views,website_clicks,follows_and_unfollows"
    data = await graph(
        "GET",
        f"{(await _ig_id())}/insights",
        {
            "metric": metrics,
            "period": "day",
            "metric_type": "total_value",
            "since": int(since.timestamp()),
            "until": int(until.timestamp()),
        },
    )
    out: dict[str, Any] = {"days": days}
    for item in data.get("data", []):
        tv = item.get("total_value", {})
        if tv.get("breakdowns"):
            out[item["name"]] = {
                r["dimension_values"][0]: r["value"]
                for b in tv["breakdowns"]
                for r in b.get("results", [])
            } or tv.get("value")
        else:
            out[item["name"]] = tv.get("value")
    return out


# ---------- Posts ----------

@mcp.tool(annotations=READ)
async def get_recent_posts(limit: int = 10) -> list[dict]:
    """Most recent posts and reels (up to 50): caption, type, link, date, likes and comment counts."""
    limit = max(1, min(int(limit), 50))
    data = await graph(
        "GET",
        f"{(await _ig_id())}/media",
        {
            "fields": "id,caption,media_type,media_product_type,permalink,timestamp,like_count,comments_count",
            "limit": limit,
        },
    )
    return data.get("data", [])


@mcp.tool(annotations=READ)
async def get_post_insights(post_id: str) -> dict:
    """Performance of one post or reel: views, reach, likes, comments, shares, saves, total interactions."""
    data = await graph(
        "GET",
        f"{post_id}/insights",
        {"metric": "views,reach,likes,comments,shares,saved,total_interactions"},
    )
    return {item["name"]: (item.get("values") or [{}])[0].get("value") for item in data.get("data", [])}


# ---------- Comments ----------

def _shape_comment(c: dict) -> dict:
    return {
        "comment_id": c.get("id"),
        "from": c.get("username"),
        "text": c.get("text"),
        "when": c.get("timestamp"),
        "likes": c.get("like_count"),
        "replies": [
            {"from": r.get("username"), "text": r.get("text"), "when": r.get("timestamp")}
            for r in (c.get("replies") or {}).get("data", [])
        ],
    }


@mcp.tool(annotations=READ)
async def get_post_comments(post_id: str, limit: int = 50) -> list[dict]:
    """Comments on one post, newest first, each with its replies."""
    limit = max(1, min(int(limit), 100))
    data = await graph(
        "GET",
        f"{post_id}/comments",
        {"fields": "id,text,username,timestamp,like_count,replies{id,text,username,timestamp}", "limit": limit},
    )
    return [_shape_comment(c) for c in data.get("data", [])]


@mcp.tool(annotations=READ)
async def find_unanswered_comments(posts_to_check: int = 10) -> list[dict]:
    """Comments from other people that the account has not replied to yet, across the most recent posts.
    Use this to triage what needs a reply."""
    posts_to_check = max(1, min(int(posts_to_check), 25))
    me = (await _own_username()).lower()
    posts = await get_recent_posts(posts_to_check)
    out: list[dict] = []
    for p in posts:
        if not p.get("comments_count"):
            continue
        for c in await get_post_comments(p["id"], 100):
            if (c["from"] or "").lower() == me:
                continue
            if any((r["from"] or "").lower() == me for r in c["replies"]):
                continue
            c["post_link"] = p.get("permalink")
            c["post_caption_start"] = (p.get("caption") or "")[:120]
            out.append(c)
    return out


@mcp.tool(annotations=SEND)
async def reply_to_comment(comment_id: str, message: str) -> dict:
    """POSTS A PUBLIC REPLY as the account. Only call after the account owner has approved this exact wording
    in the conversation. If sending is switched off on the server, the draft comes back unsent."""
    message = message.strip()
    if not message:
        raise GraphError("The reply is empty.")
    if not _sending_allowed():
        return {"sent": False, "reason": "Sending is switched off on the server (ALLOW_SENDING).", "draft": message}
    data = await graph("POST", f"{comment_id}/replies", {"message": message})
    return {"sent": True, "reply_id": data.get("id"), "text": message}


# ---------- Publishing (two steps: prepare, then publish after the account owner's yes) ----------

def _publishing_allowed() -> bool:
    return os.environ.get("ALLOW_PUBLISHING", "").strip().lower() == "true"


_VIDEO_EXT = (".mp4", ".mov", ".m4v")


def _is_video(url: str) -> bool:
    return url.split("?", 1)[0].lower().endswith(_VIDEO_EXT)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True))
async def prepare_post(post_type: str, media_urls: list[str], caption: str = "") -> dict:
    """Gets a post ready on Instagram WITHOUT publishing it. Nothing is visible to anyone yet.
    post_type: "image" (one image), "reel" (one video), or "carousel" (2-10 images and/or videos).
    media_urls: public https links to the files (Instagram fetches them itself; JPEG for images, MP4/MOV for video).
    Returns a container_id. Show the account owner the caption and media, and only call publish_post after they say yes.
    Prepared posts expire after 24 hours."""
    post_type = post_type.strip().lower()
    urls = [u.strip() for u in media_urls if u and u.strip()]
    if not urls or any(not u.startswith("https://") for u in urls):
        raise GraphError("media_urls must be public https links.")
    ig = (await _ig_id())
    if post_type == "image":
        if len(urls) != 1 or _is_video(urls[0]):
            raise GraphError("An image post takes exactly one image link.")
        c = await graph("POST", f"{ig}/media", {"image_url": urls[0], "caption": caption})
    elif post_type == "reel":
        if len(urls) != 1 or not _is_video(urls[0]):
            raise GraphError("A reel takes exactly one video link (.mp4 or .mov).")
        c = await graph(
            "POST", f"{ig}/media",
            {"media_type": "REELS", "video_url": urls[0], "caption": caption, "share_to_feed": "true"},
        )
    elif post_type == "carousel":
        if not 2 <= len(urls) <= 10:
            raise GraphError("A carousel takes 2 to 10 links.")
        children = []
        for u in urls:
            p = {"is_carousel_item": "true"}
            if _is_video(u):
                p.update({"media_type": "VIDEO", "video_url": u})
            else:
                p["image_url"] = u
            children.append((await graph("POST", f"{ig}/media", p))["id"])
        c = await graph(
            "POST", f"{ig}/media",
            {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption},
        )
    else:
        raise GraphError('post_type must be "image", "reel" or "carousel".')
    return {
        "container_id": c.get("id"),
        "post_type": post_type,
        "media": urls,
        "caption": caption,
        "published": False,
        "next": "Show the account owner this caption and media. Publish only after their yes.",
        "publishing_switched_on": _publishing_allowed(),
    }


@mcp.tool(annotations=READ)
async def check_post_ready(container_id: str) -> dict:
    """Whether a prepared post has finished processing (videos take a minute or two).
    FINISHED = ready to publish; IN_PROGRESS = wait; ERROR or EXPIRED = prepare it again."""
    data = await graph("GET", container_id, {"fields": "status_code,status"})
    return {"container_id": container_id, "status": data.get("status_code"), "detail": data.get("status")}


@mcp.tool(annotations=SEND)
async def publish_post(container_id: str) -> dict:
    """PUBLISHES A PREPARED POST to the Instagram account, publicly. Only call after the account owner has seen
    this exact post (caption and media) in the conversation and said yes. If publishing is switched off
    on the server, nothing is published."""
    if not _publishing_allowed():
        return {"published": False, "reason": "Publishing is switched off on the server (ALLOW_PUBLISHING).",
                "container_id": container_id}
    status = (await graph("GET", container_id, {"fields": "status_code"})).get("status_code")
    if status and status != "FINISHED":
        return {"published": False, "reason": f"Not ready yet (status {status}). Check again shortly.",
                "container_id": container_id}
    pub = await graph("POST", f"{(await _ig_id())}/media_publish", {"creation_id": container_id})
    media_id = pub.get("id")
    link = None
    if media_id:
        try:
            link = (await graph("GET", media_id, {"fields": "permalink"})).get("permalink")
        except GraphError:
            pass
    return {"published": True, "media_id": media_id, "link": link}


# ---------- DMs ----------

@mcp.tool(annotations=READ)
async def list_dm_conversations(limit: int = 20) -> list[dict]:
    """Recent Instagram DM threads: who, when last updated, and the latest few messages.
    Note: until Meta approves the app (App Review), Instagram may only return threads with people who
    have a role on the Meta app."""
    limit = max(1, min(int(limit), 50))
    page_id = await _page_id()
    data = await graph(
        "GET",
        f"{page_id}/conversations",
        {
            "platform": "instagram",
            "fields": "id,updated_time,participants,messages.limit(3){id,message,from,created_time}",
            "limit": limit,
        },
    )
    me = (await _own_username()).lower()
    out = []
    for conv in data.get("data", []):
        people = [
            {"username": p.get("username"), "id": p.get("id")}
            for p in (conv.get("participants") or {}).get("data", [])
            if (p.get("username") or "").lower() != me
        ]
        out.append(
            {
                "conversation_id": conv.get("id"),
                "with": people,
                "updated": conv.get("updated_time"),
                "latest_messages": [
                    {"from": (m.get("from") or {}).get("username"), "text": m.get("message"), "when": m.get("created_time")}
                    for m in (conv.get("messages") or {}).get("data", [])
                ],
            }
        )
    return out


@mcp.tool(annotations=READ)
async def get_dm_conversation(conversation_id: str, limit: int = 25) -> list[dict]:
    """Messages in one DM thread (Instagram DM or Facebook Messenger), newest first. The sender's `id` is what
    send_dm_reply (Instagram) or fb_send_messenger_reply (Facebook) needs."""
    limit = max(1, min(int(limit), 100))
    data = await graph(
        "GET",
        conversation_id,
        {"fields": f"messages.limit({limit}){{id,message,from,created_time}}"},
    )
    return [
        {
            "from": (m.get("from") or {}).get("username") or (m.get("from") or {}).get("name"),
            "from_id": (m.get("from") or {}).get("id"),
            "text": m.get("message"),
            "when": m.get("created_time"),
        }
        for m in (data.get("messages") or {}).get("data", [])
    ]


@mcp.tool(annotations=SEND)
async def send_dm_reply(recipient_id: str, message: str) -> dict:
    """SENDS A DM as the account to a person who messaged first (Instagram allows replies within 24 hours
    of their last message). Only call after the account owner has approved this exact wording in the conversation.
    If sending is switched off on the server, the draft comes back unsent."""
    message = message.strip()
    if not message:
        raise GraphError("The message is empty.")
    if not _sending_allowed():
        return {"sent": False, "reason": "Sending is switched off on the server (ALLOW_SENDING).", "draft": message}
    page_id = await _page_id()
    data = await graph(
        "POST",
        f"{page_id}/messages",
        json={"recipient": {"id": recipient_id}, "message": {"text": message}, "messaging_type": "RESPONSE"},
    )
    return {"sent": True, "message_id": data.get("message_id"), "text": message}


# ---------- Facebook Page ----------

def _shape_fb_comment(c: dict) -> dict:
    return {
        "comment_id": c.get("id"),
        "from": (c.get("from") or {}).get("name"),
        "from_id": (c.get("from") or {}).get("id"),
        "text": c.get("message"),
        "when": c.get("created_time"),
        "replies": [
            {"from": (r.get("from") or {}).get("name"), "from_id": (r.get("from") or {}).get("id"),
             "text": r.get("message"), "when": r.get("created_time")}
            for r in (c.get("comments") or {}).get("data", [])
        ],
    }


@mcp.tool(annotations=READ)
async def fb_get_page_posts(limit: int = 10) -> list[dict]:
    """Recent posts on the Facebook Page: text, link, date, reaction, comment and share counts."""
    limit = max(1, min(int(limit), 50))
    data = await graph(
        "GET",
        f"{await _page_id()}/posts",
        {
            "fields": "id,message,created_time,permalink_url,shares,"
                      "reactions.summary(true).limit(0),comments.summary(true).limit(0)",
            "limit": limit,
        },
    )
    return [
        {
            "post_id": p.get("id"),
            "text": p.get("message"),
            "when": p.get("created_time"),
            "link": p.get("permalink_url"),
            "reactions": ((p.get("reactions") or {}).get("summary") or {}).get("total_count"),
            "comments": ((p.get("comments") or {}).get("summary") or {}).get("total_count"),
            "shares": (p.get("shares") or {}).get("count", 0),
        }
        for p in data.get("data", [])
    ]


@mcp.tool(annotations=READ)
async def fb_get_post_comments(post_id: str, limit: int = 50) -> list[dict]:
    """Comments on one Facebook Page post, each with its replies."""
    limit = max(1, min(int(limit), 100))
    data = await graph(
        "GET",
        f"{post_id}/comments",
        {"fields": "id,message,from,created_time,comments{id,message,from,created_time}", "limit": limit},
    )
    return [_shape_fb_comment(c) for c in data.get("data", [])]


@mcp.tool(annotations=READ)
async def fb_find_unanswered_comments(posts_to_check: int = 10) -> list[dict]:
    """Comments from other people on recent Facebook Page posts that the Page has not replied to yet."""
    posts_to_check = max(1, min(int(posts_to_check), 25))
    page = await _page_id()
    out: list[dict] = []
    for p in await fb_get_page_posts(posts_to_check):
        if not p.get("comments"):
            continue
        for c in await fb_get_post_comments(p["post_id"], 100):
            if c["from_id"] == page:
                continue
            if any(r["from_id"] == page for r in c["replies"]):
                continue
            c["post_link"] = p.get("link")
            c["post_text_start"] = (p.get("text") or "")[:120]
            out.append(c)
    return out


@mcp.tool(annotations=SEND)
async def fb_reply_to_comment(comment_id: str, message: str) -> dict:
    """POSTS A PUBLIC REPLY as the Facebook Page. Only call after the account owner has approved this exact
    wording in the conversation. If sending is switched off on the server, the draft comes back unsent."""
    message = message.strip()
    if not message:
        raise GraphError("The reply is empty.")
    if not _sending_allowed():
        return {"sent": False, "reason": "Sending is switched off on the server (ALLOW_SENDING).", "draft": message}
    data = await graph("POST", f"{comment_id}/comments", {"message": message})
    return {"sent": True, "reply_id": data.get("id"), "text": message}


_FB_INSIGHT_METRICS = [
    "page_impressions_unique",
    "page_post_engagements",
    "page_views_total",
    "page_daily_follows_unique",
    "page_daily_unfollows_unique",
]


@mcp.tool(annotations=READ)
async def fb_get_page_insights(days: int = 7) -> dict:
    """Facebook Page totals over the last `days` days (1-30): people reached, post engagements, Page views,
    new follows and unfollows. A number Meta no longer provides is listed under "unavailable"."""
    days = max(1, min(int(days), 30))
    until = datetime.now(timezone.utc)
    since = until - timedelta(days=days)
    page = await _page_id()
    out: dict[str, Any] = {"days": days}
    unavailable = []
    for metric in _FB_INSIGHT_METRICS:
        try:
            data = await graph(
                "GET", f"{page}/insights",
                {"metric": metric, "period": "day", "since": int(since.timestamp()), "until": int(until.timestamp())},
            )
        except GraphError:
            unavailable.append(metric)
            continue
        total = 0
        for item in data.get("data", []):
            for v in item.get("values", []):
                if isinstance(v.get("value"), (int, float)):
                    total += v["value"]
        out[metric] = total
    if unavailable:
        out["unavailable"] = unavailable
    return out


@mcp.tool(annotations=SEND)
async def fb_publish_post(message: str, link: str = "", image_url: str = "") -> dict:
    """PUBLISHES A POST to the Facebook Page, publicly and straight away. First show the account owner the exact
    text (and image or link) in the conversation, and only call this after she says yes. Optional: one link, or
    one public https image link (not both). If publishing is switched off on the server, nothing is published."""
    message = message.strip()
    if not message:
        raise GraphError("The post text is empty.")
    if link and image_url:
        raise GraphError("Use a link or an image, not both.")
    for u in (link, image_url):
        if u and not u.startswith("https://"):
            raise GraphError("Links must start with https://")
    if not _publishing_allowed():
        return {"published": False, "reason": "Publishing is switched off on the server (ALLOW_PUBLISHING).",
                "draft": {"text": message, "link": link or None, "image_url": image_url or None}}
    page = await _page_id()
    if image_url:
        data = await graph("POST", f"{page}/photos", {"url": image_url, "caption": message})
        post_id = data.get("post_id") or data.get("id")
    else:
        params = {"message": message}
        if link:
            params["link"] = link
        data = await graph("POST", f"{page}/feed", params)
        post_id = data.get("id")
    permalink = None
    if post_id:
        try:
            permalink = (await graph("GET", post_id, {"fields": "permalink_url"})).get("permalink_url")
        except GraphError:
            pass
    return {"published": True, "post_id": post_id, "link": permalink}


@mcp.tool(annotations=READ)
async def fb_list_messenger_conversations(limit: int = 20) -> list[dict]:
    """Recent Facebook Messenger conversations with the Page, with the latest few messages."""
    limit = max(1, min(int(limit), 50))
    page = await _page_id()
    data = await graph(
        "GET",
        f"{page}/conversations",
        {"fields": "id,updated_time,participants,messages.limit(3){id,message,from,created_time}", "limit": limit},
    )
    out = []
    for conv in data.get("data", []):
        out.append({
            "conversation_id": conv.get("id"),
            "with": [
                {"name": p.get("name"), "id": p.get("id")}
                for p in (conv.get("participants") or {}).get("data", []) if p.get("id") != page
            ],
            "updated": conv.get("updated_time"),
            "latest_messages": [
                {"from": (m.get("from") or {}).get("name"), "from_id": (m.get("from") or {}).get("id"),
                 "text": m.get("message"), "when": m.get("created_time")}
                for m in (conv.get("messages") or {}).get("data", [])
            ],
        })
    return out


@mcp.tool(annotations=SEND)
async def fb_send_messenger_reply(recipient_id: str, message: str) -> dict:
    """SENDS A MESSENGER REPLY as the Page to someone who messaged first (Meta allows replies within
    24 hours of their last message). Use get_dm_conversation to read a thread and find the person's id. Only call
    after the account owner has approved this exact wording. If sending is switched off on the server, the draft comes back unsent."""
    message = message.strip()
    if not message:
        raise GraphError("The message is empty.")
    if not _sending_allowed():
        return {"sent": False, "reason": "Sending is switched off on the server (ALLOW_SENDING).", "draft": message}
    data = await graph(
        "POST",
        f"{await _page_id()}/messages",
        json={"recipient": {"id": recipient_id}, "message": {"text": message}, "messaging_type": "RESPONSE"},
    )
    return {"sent": True, "message_id": data.get("message_id"), "text": message}


# ---------- Health ----------

@mcp.tool(annotations=READ)
async def check_connection() -> dict:
    """Confirms the token works and shows which Page and Instagram account it is connected to,
    and whether sending and publishing are switched on."""
    page = await graph("GET", "me", {"fields": "id,name"})
    prof = await graph("GET", (await _ig_id()), {"fields": "username"})
    return {
        "page": page.get("name"),
        "instagram": prof.get("username"),
        "sending_switched_on": _sending_allowed(),
        "publishing_switched_on": _publishing_allowed(),
    }


# ---------- HTTP app: secret path gate ----------

_inner = mcp.streamable_http_app()  # serves /mcp; its lifespan runs the session manager


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await _inner(scope, receive, send)
        return
    if scope["type"] != "http":
        return
    path = scope.get("path", "")
    if path == "/healthz":
        await _plain(send, 200, b"ok")
        return
    secret = os.environ.get("MCP_SECRET", "")
    expected = f"/{secret}/mcp"
    if len(secret) < 32 or not hmac.compare_digest(path.rstrip("/").encode(), expected.encode()):
        await _plain(send, 404, b"Not Found")
        return
    scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
    await _inner(scope, receive, send)


async def _plain(send, status: int, body: bytes):
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": body})


if __name__ == "__main__":
    import uvicorn

    # access_log off: the request path contains the secret
    uvicorn.run("server:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), log_level="info", access_log=False)
