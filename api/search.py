from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote
from threading import Lock
from time import time
import json
import logging
import urllib.request

import yt_dlp

try:
    from ytmusicapi import YTMusic
except Exception:
    YTMusic = None


LOG = logging.getLogger("soundflow-search")
logging.basicConfig(level=logging.INFO)

MAX_QUERY_LENGTH = 200
RESULTS_PER_PAGE = 30
YT_MUSIC_LIMIT = 50
ARTWORK_CACHE_TTL = 60 * 60  # 1 hour
SUGGESTION_TIMEOUT = 4

_YTMUSIC = None
_YTMUSIC_DISABLED = False

# Cache: video_id -> (saved_timestamp, thumbnail_list, source)
_ARTWORK_CACHE = {}
_ARTWORK_LOCK = Lock()


def json_response(handler, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store, max-age=0")
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def clean_text(value, fallback=""):
    if value is None:
        return fallback
    return str(value).strip()


def valid_video_id(value):
    value = clean_text(value)
    return (
        len(value) == 11
        and all(c.isascii() and (c.isalnum() or c in "_-") for c in value)
    )


def extract_video_id(value):
    value = clean_text(value)
    if value.startswith("https://www.youtube.com/watch?v="):
        value = value.split("v=", 1)[1].split("&", 1)[0]
    elif value.startswith("https://youtu.be/"):
        value = value.rsplit("/", 1)[-1].split("?", 1)[0]
    return value if valid_video_id(value) else ""


def normalize_thumbnails(items):
    """Keep valid thumbnail URLs and sort largest reported image first."""
    if not isinstance(items, list):
        return []

    cleaned = []
    seen = set()

    for item in items:
        if not isinstance(item, dict):
            continue

        url = clean_text(item.get("url"))
        if not url or not url.startswith(("https://", "http://")) or url in seen:
            continue

        seen.add(url)

        try:
            width = int(item.get("width") or 0)
        except (TypeError, ValueError):
            width = 0

        try:
            height = int(item.get("height") or 0)
        except (TypeError, ValueError):
            height = 0

        cleaned.append({
            "url": url,
            "width": width,
            "height": height,
            "_area": width * height
        })

    cleaned.sort(key=lambda x: x["_area"], reverse=True)

    result = []
    for index, item in enumerate(cleaned):
        result.append({
            "quality": "maxres" if index == 0 else "high",
            "url": item["url"],
            "width": item["width"],
            "height": item["height"]
        })

    return result


def youtube_fallback_thumbnails(video_id, existing=None):
    """
    YouTube fallback. Try max-resolution first, then standard high quality.
    The browser can use onError to move to the next URL if maxres is absent.
    """
    urls = [
        f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
        f"https://i.ytimg.com/vi/{video_id}/sddefault.jpg",
        f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    ]

    result = []
    seen = set()

    for url in urls:
        if url not in seen:
            result.append({
                "quality": "high" if "hqdefault" in url else "maxres",
                "url": url
            })
            seen.add(url)

    # Preserve yt-dlp's own thumbnail as a final fallback.
    for item in existing or []:
        url = clean_text(item.get("url")) if isinstance(item, dict) else ""
        if url and url not in seen:
            result.append({"quality": "high", "url": url})
            seen.add(url)

    return result


def normalize_entry(entry):
    if not isinstance(entry, dict):
        return None

    video_id = extract_video_id(entry.get("id") or entry.get("url"))
    if not video_id:
        return None

    title = clean_text(entry.get("title"), "Untitled")
    author = clean_text(
        entry.get("channel") or entry.get("uploader") or entry.get("creator"),
        "YouTube"
    )

    duration = entry.get("duration")
    try:
        duration = max(0, int(float(duration))) if duration is not None else 0
    except (TypeError, ValueError, OverflowError):
        duration = 0

    timestamp = entry.get("release_timestamp") or entry.get("timestamp")
    try:
        published = int(timestamp) if timestamp is not None else None
    except (TypeError, ValueError, OverflowError):
        published = None

    raw_thumbnails = entry.get("thumbnails") or []
    if not raw_thumbnails and entry.get("thumbnail"):
        raw_thumbnails = [{"url": entry.get("thumbnail")}]

    thumbnails = normalize_thumbnails(raw_thumbnails)

    result = {
        "type": "video",
        "videoId": video_id,
        "title": title,
        "author": author,
        "lengthSeconds": duration,
        "videoThumbnails": thumbnails,
        "artworkSource": "youtube"
    }

    if published is not None:
        result["published"] = published

    return result


def search_youtube(query, page):
    start = (page - 1) * RESULTS_PER_PAGE + 1
    end = start + RESULTS_PER_PAGE - 1

    # Request enough results to reach the requested page.
    search_term = f"ytsearch{end}:{query}"

    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "ignoreerrors": True,
        "noplaylist": False,
        "playliststart": start,
        "playlistend": end,
        "socket_timeout": 15,
        "retries": 1,
        "extractor_retries": 1,
        "cachedir": False,
        "logger": LOG
    }

    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(search_term, download=False)

    if not isinstance(info, dict):
        return []

    entries = info.get("entries")
    if entries is None:
        entries = [info]

    results = []
    for entry in entries:
        normalized = normalize_entry(entry)
        if normalized:
            results.append(normalized)

    return results


def get_ytmusic():
    global _YTMUSIC, _YTMUSIC_DISABLED

    if YTMusic is None or _YTMUSIC_DISABLED:
        return None

    if _YTMUSIC is None:
        try:
            _YTMUSIC = YTMusic()
            LOG.info("YouTube Music API initialized")
        except Exception:
            LOG.exception("YouTube Music initialization failed")
            _YTMUSIC_DISABLED = True
            return None

    return _YTMUSIC


def cached_artwork(video_id):
    now = time()
    with _ARTWORK_LOCK:
        cached = _ARTWORK_CACHE.get(video_id)
        if not cached:
            return None

        saved_at, thumbnails = cached
        if now - saved_at > ARTWORK_CACHE_TTL:
            _ARTWORK_CACHE.pop(video_id, None)
            return None

        return thumbnails


def save_artwork(video_id, thumbnails):
    with _ARTWORK_LOCK:
        _ARTWORK_CACHE[video_id] = (time(), thumbnails)


def lookup_music_artwork(video_id, title, artist):
    """
    Only accept a YouTube Music result with the exact same videoId.
    This avoids attaching another song's cover to the wrong result.
    """
    cached = cached_artwork(video_id)
    if cached:
        return cached

    ytmusic = get_ytmusic()
    if ytmusic is None:
        return None

    search_text = " ".join(part for part in (title, artist) if part).strip()
    if not search_text:
        return None

    try:
        songs = ytmusic.search(
            search_text,
            filter="songs",
            limit=YT_MUSIC_LIMIT
        )

        for song in songs or []:
            if not isinstance(song, dict):
                continue

            music_video_id = clean_text(song.get("videoId"))
            if music_video_id != video_id:
                continue

            thumbnails = normalize_thumbnails(song.get("thumbnails") or [])
            if thumbnails:
                save_artwork(video_id, thumbnails)
                return thumbnails

    except Exception:
        LOG.warning(
            "YouTube Music artwork lookup failed for %s",
            video_id,
            exc_info=True
        )

    return None


def add_artwork(results):
    for result in results:
        video_id = result.get("videoId")
        if not video_id:
            continue

        music_thumbnails = lookup_music_artwork(
            video_id,
            result.get("title", ""),
            result.get("author", "")
        )

        if music_thumbnails:
            result["videoThumbnails"] = music_thumbnails
            result["artworkSource"] = "youtube-music"
        else:
            # Keep YouTube thumbnails only when no exact YT Music match exists.
            result["videoThumbnails"] = youtube_fallback_thumbnails(
                video_id,
                result.get("videoThumbnails")
            )
            result["artworkSource"] = "youtube"

    return results


def search_suggestions(query):
    url = (
        "https://suggestqueries.google.com/complete/search"
        "?client=firefox&ds=yt&q=" + quote(query)
    )

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(request, timeout=SUGGESTION_TIMEOUT) as response:
        payload = json.loads(response.read().decode("utf-8"))

    suggestions = payload[1] if isinstance(payload, list) and len(payload) > 1 else []
    return [clean_text(item) for item in suggestions if clean_text(item)][:8]


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        json_response(self, 200, {"ok": True})

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        suggestion_query = clean_text((params.get("suggest") or [""])[0])
        if suggestion_query:
            if len(suggestion_query) > MAX_QUERY_LENGTH:
                json_response(self, 400, {"error": "Search query is too long."})
                return

            try:
                json_response(self, 200, search_suggestions(suggestion_query))
            except Exception:
                LOG.warning("Suggestion lookup failed", exc_info=True)
                json_response(self, 200, [])
            return

        query = clean_text((params.get("q") or [""])[0])
        raw_page = clean_text((params.get("page") or ["1"])[0])

        if not query:
            json_response(
                self, 400,
                {"error": "Missing search query. Use ?q=Song+name"}
            )
            return

        if len(query) > MAX_QUERY_LENGTH:
            json_response(self, 400, {"error": "Search query is too long."})
            return

        try:
            page = max(1, int(raw_page))
        except (TypeError, ValueError):
            page = 1

        try:
            results = search_youtube(query, page)
            results = add_artwork(results)
            json_response(self, 200, results)

        except Exception as exc:
            LOG.exception("SoundFlow YouTube search failed")
            json_response(
                self, 502,
                {
                    "error": "YouTube search failed.",
                    "detail": str(exc)[:500]
                }
            )

    def log_message(self, fmt, *args):
        LOG.info("%s - %s", self.address_string(), fmt % args)
