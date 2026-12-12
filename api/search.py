from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote
import json
import logging
import json as json_module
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

def normalize_entry(entry):
    if not isinstance(entry, dict):
        return None

    video_id = clean_text(entry.get("id") or entry.get("url"))
    if video_id.startswith("https://www.youtube.com/watch?v="):
        video_id = video_id.split("v=", 1)[1].split("&", 1)[0]
    elif video_id.startswith("https://youtu.be/"):
        video_id = video_id.rsplit("/", 1)[-1].split("?", 1)[0]

    if len(video_id) != 11 or not all(
        c.isascii() and (c.isalnum() or c in "_-") for c in video_id
    ):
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

    result = {
        "type": "video",
        "videoId": video_id,
        "title": title,
        "author": author,
        "lengthSeconds": duration,
    }
    if published is not None:
        result["published"] = published

    thumbnails = entry.get("thumbnails") or []
    if thumbnails:
        result["videoThumbnails"] = [
            {"quality": "maxres" if i == len(thumbnails) - 1 else "high", "url": t.get("url")}
            for i, t in enumerate(thumbnails) if isinstance(t, dict) and t.get("url")
        ]
    return result

def hi_art(url):
    """YouTube Music art links are tiny (60/120px); ask Google's image server for the original size."""
    import re
    if not isinstance(url, str) or not re.search(r"googleusercontent\.com|ggpht\.com", url):
        return url
    if re.search(r"=w\d+-h\d+", url):
        return re.sub(r"=w\d+-h\d+[^\s?]*$", "=w1200-h1200-l90-rj", url)
    if re.search(r"=s\d+", url):
        return re.sub(r"=s\d+[^\s?]*$", "=s1200", url)
    return url

def search_youtube(query, page):
    start = (page - 1) * RESULTS_PER_PAGE + 1
    search_term = "ytsearch{}:{}".format(start + RESULTS_PER_PAGE - 1, query)

    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "ignoreerrors": True,
        "noplaylist": False,
        "playliststart": start,
        "playlistend": start + RESULTS_PER_PAGE - 1,
        "socket_timeout": 15,
        "retries": 1,
        "extractor_retries": 1,
        "cachedir": False,
        "logger": LOG,
    }

    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(search_term, download=False)

    if not info:
        return []

    entries = info.get("entries") if isinstance(info, dict) else None
    if entries is None:
        entries = [info]

    results = []
    for entry in entries:
        normalized = normalize_entry(entry)
        if normalized:
            results.append(normalized)

    # Return YouTube results immediately; avoid a second synchronous artwork API call.
    return results

_ART_CACHE = {}

def _norm_title(text):
    import re
    t = (text or "").split("|")[0]
    t = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", t)
    t = re.sub(r"(?i)\b(official|video|music|song|lyrical|lyrics|full|hd|4k|audio|mv|new)\b", " ", t)
    return re.sub(r"\s+", " ", re.sub(r"[^\w\u0980-\u09ff\u0900-\u097f ]", " ", t.lower())).strip()

def _music_art_for(result):
    """Find the YouTube Music cover for one result by searching its own title + artist."""
    import difflib
    vid = result.get("videoId")
    if vid in _ART_CACHE:
        return _ART_CACHE[vid]
    title = _norm_title(result.get("title"))
    if not title:
        return None
    term = "{} {}".format(title, clean_text(result.get("author")) or "").strip()
    art = None
    try:
        for song in _YTMUSIC.search(term, filter="songs", limit=3) or []:
            if not isinstance(song, dict):
                continue
            urls = [t.get("url") for t in (song.get("thumbnails") or []) if isinstance(t, dict) and t.get("url")]
            if not urls:
                continue
            if clean_text(song.get("videoId")) == vid or difflib.SequenceMatcher(None, _norm_title(song.get("title")), title).ratio() >= 0.62:
                art = [{"quality": "high", "url": hi_art(urls[0])}, {"quality": "maxres", "url": hi_art(urls[-1])}]
                break
    except Exception:
        return None
    if len(_ART_CACHE) > 3000:
        _ART_CACHE.clear()
    _ART_CACHE[vid] = art
    return art

def add_youtube_music_artwork(query, results, page):
    global _YTMUSIC, _YTMUSIC_DISABLED
    if not results or YTMusic is None or _YTMUSIC_DISABLED:
        return

    try:
        if _YTMUSIC is None:
            _YTMUSIC = YTMusic()

        if page == 1:
            songs = _YTMUSIC.search(query, filter="songs", limit=RESULTS_PER_PAGE)
            artwork_by_id = {}
            for song in songs or []:
                if not isinstance(song, dict):
                    continue
                video_id = clean_text(song.get("videoId"))
                thumbs = song.get("thumbnails") or []
                urls = [t.get("url") for t in thumbs if isinstance(t, dict) and t.get("url")]
                if video_id and urls:
                    artwork_by_id[video_id] = [
                        {"quality": "high", "url": hi_art(urls[0])},
                        {"quality": "maxres", "url": hi_art(urls[-1])},
                    ]
            for result in results:
                music_art = artwork_by_id.get(result.get("videoId"))
                if music_art:
                    result["videoThumbnails"] = music_art
                    result["artworkSource"] = "youtube-music"

        # every result the search above did not cover: look its cover up by title + artist, in parallel
        todo = [r for r in results if r.get("artworkSource") != "youtube-music"]
        if todo:
            from concurrent.futures import ThreadPoolExecutor, wait
            ex = ThreadPoolExecutor(max_workers=8)
            futs = {ex.submit(_music_art_for, r): r for r in todo}
            done, _ = wait(list(futs), timeout=3)
            for f in done:
                try:
                    art = f.result()
                except Exception:
                    art = None
                if art:
                    futs[f]["videoThumbnails"] = art
                    futs[f]["artworkSource"] = "youtube-music"
            ex.shutdown(wait=False)
    except Exception:
        LOG.warning("YouTube Music artwork lookup failed; using YouTube thumbnails", exc_info=True)

def search_suggestions(query):
    """Fetch live YouTube autocomplete suggestions for the search box."""
    url = (
        "https://suggestqueries.google.com/complete/search"
        "?client=firefox&ds=yt&q=" + quote(query)
    )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        payload = json_module.loads(response.read().decode("utf-8"))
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
            json_response(self, 400, {"error": "Missing search query. Use ?q=Song+name"})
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
            add_youtube_music_artwork(query, results, page)
            json_response(self, 200, results)
        except Exception as exc:
            LOG.exception("SoundFlow YouTube search failed")
            json_response(self, 502, {
                "error": "YouTube search failed.",
                "detail": str(exc)[:500]
            })

    def log_message(self, fmt, *args):
        LOG.info("%s - %s", self.address_string(), fmt % args)
