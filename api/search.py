from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote
import json
import logging
import json as json_module
import urllib.request
import re
from threading import Lock
import yt_dlp

try:
    from ytmusicapi import YTMusic
except Exception:
    YTMusic = None


LOG = logging.getLogger("soundflow-search")
logging.basicConfig(level=logging.INFO)

MAX_QUERY_LENGTH = 200
RESULTS_PER_PAGE = 30

_YTMUSIC = None
_YTMUSIC_DISABLED = False

_ARTWORK_CACHE = {}
_CACHE_LOCK = Lock()

YT_ARTWORK_FALLBACK = True


# -----------------------------------------
# JSON RESPONSE
# -----------------------------------------

def json_response(handler, status, payload):

    body = json.dumps(
        payload,
        ensure_ascii=False
    ).encode("utf-8")

    handler.send_response(status)

    handler.send_header(
        "Content-Type",
        "application/json; charset=utf-8"
    )

    handler.send_header(
        "Cache-Control",
        "no-store, max-age=0"
    )

    handler.send_header(
        "Access-Control-Allow-Origin",
        "*"
    )

    handler.send_header(
        "Access-Control-Allow-Methods",
        "GET, OPTIONS"
    )

    handler.send_header(
        "Access-Control-Allow-Headers",
        "Content-Type"
    )

    handler.send_header(
        "Content-Length",
        str(len(body))
    )

    handler.end_headers()
    handler.wfile.write(body)


# -----------------------------------------
# TEXT CLEANER
# -----------------------------------------

def clean_text(value, fallback=""):

    if value is None:
        return fallback

    return str(value).strip()


# -----------------------------------------
# VIDEO ID VALIDATION
# -----------------------------------------

def valid_video_id(video_id):

    return (
        len(video_id) == 11
        and all(
            c.isascii() and (
                c.isalnum() or c in "_-"
            )
            for c in video_id
        )
    )


# -----------------------------------------
# THUMBNAIL URL QUALITY
# -----------------------------------------

def improve_thumbnail_url(url):

    if not url:
        return url

    # Request a larger image from YouTube's image CDN.
    url = re.sub(
        r'w\d+-h\d+',
        'w1200-h1200',
        url
    )

    return url


def thumbnail_dimensions(item):

    try:

        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)

        return width * height

    except (ValueError, TypeError):

        return 0


def normalize_thumbnails(thumbnails):

    if not isinstance(thumbnails, list):
        return []

    valid = []

    for item in thumbnails:

        if not isinstance(item, dict):
            continue

        url = item.get("url")

        if not url:
            continue

        valid.append({
            "url": url,
            "width": item.get("width", 0),
            "height": item.get("height", 0)
        })

    valid.sort(
        key=thumbnail_dimensions,
        reverse=True
    )

    result = []

    for index, item in enumerate(valid):

        url = improve_thumbnail_url(
            item["url"]
        )

        result.append({
            "quality": (
                "maxres" if index == 0 else "high"
            ),
            "url": url,
            "width": item["width"],
            "height": item["height"]
        })

    return result


# -----------------------------------------
# NORMALIZE YOUTUBE RESULT
# -----------------------------------------

def normalize_entry(entry):

    if not isinstance(entry, dict):
        return None

    video_id = clean_text(
        entry.get("id") or entry.get("url")
    )

    if video_id.startswith(
        "https://www.youtube.com/watch?v="
    ):

        video_id = (
            video_id.split("v=", 1)[1]
            .split("&", 1)[0]
        )

    elif video_id.startswith(
        "https://youtu.be/"
    ):

        video_id = (
            video_id.rsplit("/", 1)[-1]
            .split("?", 1)[0]
        )

    if not valid_video_id(video_id):
        return None

    title = clean_text(
        entry.get("title"),
        "Untitled"
    )

    author = clean_text(
        entry.get("channel")
        or entry.get("uploader")
        or entry.get("creator"),
        "YouTube"
    )

    duration = entry.get("duration")

    try:

        duration = (
            max(0, int(float(duration)))
            if duration is not None
            else 0
        )

    except (ValueError, TypeError, OverflowError):

        duration = 0

    timestamp = (
        entry.get("release_timestamp")
        or entry.get("timestamp")
    )

    try:

        published = (
            int(timestamp)
            if timestamp is not None
            else None
        )

    except (ValueError, TypeError, OverflowError):

        published = None

    result = {
        "type": "video",
        "videoId": video_id,
        "title": title,
        "author": author,
        "lengthSeconds": duration
    }

    if published is not None:

        result["published"] = published

    thumbnails = entry.get("thumbnails") or []

    if not thumbnails and entry.get("thumbnail"):

        thumbnails = [
            {
                "url": entry.get("thumbnail")
            }
        ]

    normalized = normalize_thumbnails(
        thumbnails
    )

    if normalized:

        result["videoThumbnails"] = normalized

    return result


# -----------------------------------------
# YOUTUBE SEARCH
# -----------------------------------------

def search_youtube(query, page):

    start = (page - 1) * RESULTS_PER_PAGE + 1

    end = start + RESULTS_PER_PAGE - 1

    search_term = "ytsearch{}:{}".format(
        end,
        query
    )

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

        info = ydl.extract_info(
            search_term,
            download=False
        )

    if not info:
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


# -----------------------------------------
# INITIALIZE YOUTUBE MUSIC
# -----------------------------------------

def get_ytmusic():

    global _YTMUSIC
    global _YTMUSIC_DISABLED

    if YTMusic is None:
        return None

    if _YTMUSIC_DISABLED:
        return None

    if _YTMUSIC is None:

        try:

            _YTMUSIC = YTMusic()

            LOG.info(
                "YouTube Music initialized"
            )

        except Exception:

            LOG.exception(
                "YouTube Music initialization failed"
            )

            _YTMUSIC_DISABLED = True

            return None

    return _YTMUSIC


# -----------------------------------------
# YOUTUBE MUSIC SEARCH CACHE
# -----------------------------------------

def get_music_artwork_map(query):

    cache_key = query.lower().strip()

    with _CACHE_LOCK:

        if cache_key in _ARTWORK_CACHE:

            return _ARTWORK_CACHE[cache_key]

    ytmusic = get_ytmusic()

    if ytmusic is None:
        return {}

    artwork_map = {}

    try:

        # Search actual YouTube Music songs.
        songs = ytmusic.search(
            query,
            filter="songs",
            limit=100
        )

        for song in songs or []:

            if not isinstance(song, dict):
                continue

            video_id = clean_text(
                song.get("videoId")
            )

            if not valid_video_id(video_id):
                continue

            thumbnails = normalize_thumbnails(
                song.get("thumbnails") or []
            )

            if not thumbnails:
                continue

            artwork_map[video_id] = thumbnails

        with _CACHE_LOCK:

            _ARTWORK_CACHE[cache_key] = artwork_map

        LOG.info(
            "YouTube Music artwork found: %s",
            len(artwork_map)
        )

    except Exception:

        LOG.exception(
            "YouTube Music artwork search failed"
        )

    return artwork_map


# -----------------------------------------
# MATCH YOUTUBE MUSIC ARTWORK
# -----------------------------------------

def add_youtube_music_artwork(query, results):

    if not results:
        return results

    artwork_map = get_music_artwork_map(
        query
    )

    for result in results:

        video_id = result.get("videoId")

        if not video_id:
            continue

        music_artwork = artwork_map.get(
            video_id
        )

        if music_artwork:

            # Real YouTube Music artwork takes priority.
            result["videoThumbnails"] = music_artwork

            result["artworkSource"] = "youtube-music"

        else:

            result["artworkSource"] = "youtube"

    return results


# -----------------------------------------
# YOUTUBE FALLBACK
# -----------------------------------------

def add_youtube_fallback(results):

    if not YT_ARTWORK_FALLBACK:
        return results

    for result in results:

        video_id = result.get("videoId")

        if not video_id:
            continue

        if result.get("artworkSource") == "youtube-music":
            continue

        # Use YouTube thumbnail only when Music artwork
        # is unavailable.

        if not result.get("videoThumbnails"):

            result["videoThumbnails"] = [
                {
                    "quality": "high",
                    "url": (
                        "https://i.ytimg.com/vi/"
                        + video_id
                        + "/hqdefault.jpg"
                    )
                }
            ]

        result["artworkSource"] = "youtube"

    return results


# -----------------------------------------
# SEARCH SUGGESTIONS
# -----------------------------------------

def search_suggestions(query):

    url = (
        "https://suggestqueries.google.com/complete/search"
        "?client=firefox&ds=yt&q="
        + quote(query)
    )

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=3
    ) as response:

        payload = json_module.loads(
            response.read().decode("utf-8")
        )

    suggestions = (
        payload[1]
        if isinstance(payload, list)
        and len(payload) > 1
        else []
    )

    return [
        clean_text(item)
        for item in suggestions
        if clean_text(item)
    ][:8]


# -----------------------------------------
# HTTP HANDLER
# -----------------------------------------

class handler(BaseHTTPRequestHandler):

    def do_OPTIONS(self):

        json_response(
            self,
            200,
            {"ok": True}
        )

    def do_GET(self):

        parsed = urlparse(self.path)

        params = parse_qs(
            parsed.query
        )

        # Suggestions
        suggestion_query = clean_text(
            (params.get("suggest") or [""])[0]
        )

        if suggestion_query:

            if len(suggestion_query) > MAX_QUERY_LENGTH:

                json_response(
                    self,
                    400,
                    {
                        "error": "Search query is too long."
                    }
                )

                return

            try:

                json_response(
                    self,
                    200,
                    search_suggestions(
                        suggestion_query
                    )
                )

            except Exception:

                LOG.warning(
                    "Suggestion lookup failed",
                    exc_info=True
                )

                json_response(
                    self,
                    200,
                    []
                )

            return

        # Main search
        query = clean_text(
            (params.get("q") or [""])[0]
        )

        raw_page = clean_text(
            (params.get("page") or ["1"])[0]
        )

        if not query:

            json_response(
                self,
                400,
                {
                    "error": "Missing search query. Use ?q=Song+name"
                }
            )

            return

        if len(query) > MAX_QUERY_LENGTH:

            json_response(
                self,
                400,
                {
                    "error": "Search query is too long."
                }
            )

            return

        try:

            page = max(
                1,
                int(raw_page)
            )

        except (TypeError, ValueError):

            page = 1

        try:

            # 1. YouTube search
            results = search_youtube(
                query,
                page
            )

            # 2. YouTube Music album artwork
            results = add_youtube_music_artwork(
                query,
                results
            )

            # 3. YouTube fallback
            results = add_youtube_fallback(
                results
            )

            # 4. Return JSON
            json_response(
                self,
                200,
                results
            )

        except Exception as exc:

            LOG.exception(
                "SoundFlow search failed"
            )

            json_response(
                self,
                502,
                {
                    "error": "YouTube search failed.",
                    "detail": str(exc)[:500]
                }
            )

    def log_message(self, fmt, *args):

        LOG.info(
            "%s - %s",
            self.address_string(),
            fmt % args
        )
