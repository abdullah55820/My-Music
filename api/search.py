from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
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

_YTMUSIC = None
_YTMUSIC_DISABLED = False

# Artwork cache
_ARTWORK_CACHE = {}
_ARTWORK_LOCK = Lock()

# Maximum parallel artwork requests
ARTWORK_WORKERS = 5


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
        video_id = video_id.split("v=", 1)[1].split("&", 1)[0]

    elif video_id.startswith("https://youtu.be/"):
        video_id = video_id.rsplit("/", 1)[-1].split("?", 1)[0]

    if len(video_id) != 11 or not all(
        c.isascii() and (c.isalnum() or c in "_-")
        for c in video_id
    ):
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
    except (TypeError, ValueError, OverflowError):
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
    except (TypeError, ValueError, OverflowError):
        published = None

    result = {
        "type": "video",
        "videoId": video_id,
        "title": title,
        "author": author,
        "lengthSeconds": duration,
    }

    if published is not None:
        result["published"] = published

    # Extract YouTube thumbnails
    thumbnails = entry.get("thumbnails") or []

    if not thumbnails and entry.get("thumbnail"):
        thumbnails = [
            {"url": entry.get("thumbnail")}
        ]

    urls = []

    for thumbnail in thumbnails:

        if not isinstance(thumbnail, dict):
            continue

        url = thumbnail.get("url")

        if url and url not in urls:
            urls.append(url)

    if urls:

        result["videoThumbnails"] = [
            {
                "quality": "high",
                "url": url
            }
            for url in urls
        ]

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

        "logger": LOG,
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

    if YTMusic is None or _YTMUSIC_DISABLED:
        return None

    if _YTMUSIC is None:

        try:

            _YTMUSIC = YTMusic()

            LOG.info(
                "YouTube Music API initialized"
            )

        except Exception:

            _YTMUSIC_DISABLED = True

            LOG.exception(
                "YouTube Music initialization failed"
            )

            return None

    return _YTMUSIC


# -----------------------------------------
# EXTRACT YOUTUBE MUSIC THUMBNAILS
# -----------------------------------------

def extract_music_thumbnails(data):

    if not isinstance(data, dict):
        return []

    thumbnail_objects = []

    # get_song response
    video_details = data.get("videoDetails") or {}

    thumbnail_data = video_details.get("thumbnail") or {}

    thumbnail_objects.extend(
        thumbnail_data.get("thumbnails") or []
    )

    # Alternative response location
    microformat = data.get("microformat") or {}

    renderer = (
        microformat.get("playerMicroformatRenderer") or {}
    )

    micro_thumbnail = renderer.get("thumbnail") or {}

    thumbnail_objects.extend(
        micro_thumbnail.get("thumbnails") or []
    )

    # Direct thumbnails
    thumbnail_objects.extend(
        data.get("thumbnails") or []
    )

    urls = []

    for item in thumbnail_objects:

        if not isinstance(item, dict):
            continue

        url = item.get("url")

        if url and url not in urls:

            urls.append(url)

    if not urls:
        return []

    return [
        {
            "quality": "high",
            "url": url
        }
        for url in urls
    ]


# -----------------------------------------
# FETCH SINGLE SONG ARTWORK
# -----------------------------------------

def fetch_song_artwork(video_id):

    with _ARTWORK_LOCK:

        if video_id in _ARTWORK_CACHE:
            return _ARTWORK_CACHE[video_id]

    ytmusic = get_ytmusic()

    if ytmusic is None:
        return None

    try:

        song = ytmusic.get_song(video_id)

        thumbnails = extract_music_thumbnails(song)

        if thumbnails:

            with _ARTWORK_LOCK:
                _ARTWORK_CACHE[video_id] = thumbnails

            return thumbnails

    except Exception:

        LOG.warning(
            "Artwork lookup failed for %s",
            video_id,
            exc_info=True
        )

    return None


# -----------------------------------------
# ADD YOUTUBE MUSIC ARTWORK TO RESULTS
# -----------------------------------------

def add_youtube_music_artwork(results):

    if not results:
        return results

    if YTMusic is None or _YTMUSIC_DISABLED:
        return results

    # Only request artwork for uncached results
    pending = []

    with _ARTWORK_LOCK:

        for result in results:

            video_id = result.get("videoId")

            if not video_id:
                continue

            cached = _ARTWORK_CACHE.get(video_id)

            if cached:

                result["videoThumbnails"] = cached

                result["artworkSource"] = "youtube-music"

            else:

                pending.append(result)

    # Fetch artwork concurrently
    if pending:

        with ThreadPoolExecutor(
            max_workers=ARTWORK_WORKERS
        ) as executor:

            futures = {
                executor.submit(
                    fetch_song_artwork,
                    result["videoId"]
                ): result
                for result in pending
            }

            for future in as_completed(futures):

                result = futures[future]

                try:

                    thumbnails = future.result()

                    if thumbnails:

                        result["videoThumbnails"] = thumbnails

                        result["artworkSource"] = "youtube-music"

                except Exception:

                    LOG.warning(
                        "Artwork future failed",
                        exc_info=True
                    )

    return results


# -----------------------------------------
# THUMBNAIL FALLBACK
# -----------------------------------------

def add_fallback_thumbnails(results):

    for result in results:

        video_id = result.get("videoId")

        if not video_id:
            continue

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

        payload = json.loads(
            response.read().decode("utf-8")
        )

    suggestions = (
        payload[1]
        if isinstance(payload, list) and len(payload) > 1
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

        params = parse_qs(parsed.query)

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

                suggestions = search_suggestions(
                    suggestion_query
                )

                json_response(
                    self,
                    200,
                    suggestions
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
                    "error": (
                        "Missing search query. "
                        "Use ?q=Song+name"
                    )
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

            # 1. Search YouTube
            results = search_youtube(
                query,
                page
            )

            # 2. Get YouTube Music artwork
            results = add_youtube_music_artwork(
                results
            )

            # 3. Add fallback thumbnails
            results = add_fallback_thumbnails(
                results
            )

            # 4. Return results
            json_response(
                self,
                200,
                results
            )

        except Exception as exc:

            LOG.exception(
                "SoundFlow YouTube search failed"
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
