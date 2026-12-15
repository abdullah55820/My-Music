from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import json
import logging
import re
import time

try:
    from ytmusicapi import YTMusic
except Exception:
    YTMusic = None

LOG = logging.getLogger("soundflow-charts")
PAGE = 30
ALLOWED = ("IN", "BD")
_YT = None
_CACHE = {}
TTL = 1800


def hi_art(url):
    if not isinstance(url, str) or not re.search(r"googleusercontent\.com|ggpht\.com", url):
        return url
    if re.search(r"=w\d+-h\d+", url):
        return re.sub(r"=w\d+-h\d+[^\s?]*$", "=w1200-h1200-l90-rj", url)
    if re.search(r"=s\d+", url):
        return re.sub(r"=s\d+[^\s?]*$", "=s1200", url)
    return url


def yt():
    global _YT
    if _YT is None:
        _YT = YTMusic()
    return _YT


def norm(item):
    if not isinstance(item, dict):
        return None
    vid = str(item.get("videoId") or "").strip()
    if len(vid) != 11:
        return None
    artists = item.get("artists") or item.get("author") and [{"name": item.get("author")}] or []
    if item.get("duration_seconds") is None and isinstance(item.get("length"), str):
        try:
            parts = [int(x) for x in item["length"].split(":")]
            item["duration_seconds"] = sum(p * 60 ** i for i, p in enumerate(reversed(parts)))
        except ValueError:
            pass
    names = [a.get("name") for a in artists if isinstance(a, dict) and a.get("name")]
    author = ", ".join(names) or str(item.get("author") or "YouTube")
    urls = [t.get("url") for t in (item.get("thumbnails") or item.get("thumbnail") or []) if isinstance(t, dict) and t.get("url")]
    out = {
        "type": "video",
        "videoId": vid,
        "title": str(item.get("title") or "Untitled").strip(),
        "author": author,
        "lengthSeconds": int(item.get("duration_seconds") or 0),
        "chart": True,
    }
    if urls:
        out["videoThumbnails"] = [
            {"quality": "high", "url": hi_art(urls[0])},
            {"quality": "maxres", "url": hi_art(urls[-1])},
        ]
        out["artworkSource"] = "youtube-music"
    return out


_ART = {}


def is_square(it):
    return any("googleusercontent" in (t.get("url") or "") or "ggpht" in (t.get("url") or "") for t in it.get("videoThumbnails") or [])


def square_art(it):
    """Music videos come with a 16:9 YouTube frame: look up the real square YouTube Music cover."""
    import difflib
    vid = it["videoId"]
    if vid in _ART:
        return _ART[vid]
    art = None
    try:
        want = re.sub(r"[\(\[].*?[\)\]]", " ", it["title"]).lower().strip()
        for r in yt().search("{} {}".format(want, it["author"]).strip(), filter="songs", limit=4) or []:
            urls = [t.get("url") for t in (r.get("thumbnails") or []) if isinstance(t, dict) and t.get("url")]
            if not urls:
                continue
            ratio = difflib.SequenceMatcher(None, want, str(r.get("title") or "").lower()).ratio()
            if r.get("videoId") == vid or ratio >= 0.6:
                art = [{"quality": "high", "url": hi_art(urls[0])}, {"quality": "maxres", "url": hi_art(urls[-1])}]
                break
    except Exception:
        pass
    _ART[vid] = art
    return art


def enrich(chunk):
    todo = [c for c in chunk if not is_square(c)]
    if not todo:
        return
    from concurrent.futures import ThreadPoolExecutor, wait
    ex = ThreadPoolExecutor(max_workers=10)
    futs = {ex.submit(square_art, c): c for c in todo}
    done, _ = wait(list(futs), timeout=4)
    for f in done:
        try:
            a = f.result()
        except Exception:
            a = None
        if a:
            futs[f]["videoThumbnails"] = a
            futs[f]["artworkSource"] = "youtube-music"
    ex.shutdown(wait=False)


def items_of(block):
    if isinstance(block, dict):
        return block.get("items") or []
    if isinstance(block, list):
        return block
    return []


def playlist_tracks(pid, limit=100):
    pid = pid[2:] if pid.startswith("VL") else pid
    try:
        res = yt().get_playlist(pid, limit=limit) or {}
        return [x for x in (norm(t) for t in res.get("tracks") or []) if x]
    except Exception:
        LOG.warning("chart playlist failed %s", pid, exc_info=True)
        return []


def charts_for(country, src):
    """Chart songs for one country. YouTube Music's chart is a set of playlists (Top music videos ...)."""
    key = (country, src)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1], hit[2]
    data = {}
    try:
        data = yt().get_charts(country=country) or {}
    except Exception:
        LOG.warning("get_charts failed for %s", country, exc_info=True)
    lists = []
    for it in items_of(data.get("videos")):
        pid = it.get("playlistId") or it.get("browseId")
        if pid:
            lists.append((str(it.get("title") or ""), pid))
    out = []
    songs = [x for x in (norm(i) for i in items_of(data.get("songs"))) if x]
    if src == "top" and songs:
        out = songs
    elif lists:
        pick = lists[::-1] if src == "trend" else lists
        seen = set()
        for _, pid in pick:
            for t in playlist_tracks(pid):
                if t["videoId"] not in seen:
                    seen.add(t["videoId"])
                    out.append(t)
    fallback = bool(lists) and all("global" in t.lower() for t, _ in lists)
    _CACHE[key] = (time.time(), out, fallback)
    return out, fallback


def radio_for(video_id):
    key = ("radio", video_id)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    out = []
    try:
        res = yt().get_watch_playlist(videoId=video_id, radio=True, limit=60) or {}
        out = [x for x in (norm(t) for t in res.get("tracks") or []) if x and x["videoId"] != video_id]
    except Exception:
        LOG.warning("radio failed", exc_info=True)
    _CACHE[key] = (time.time(), out)
    return out


MOOD_ALIAS = {
    "energize": ("energ", "boost"),
    "relax": ("relax", "chill"),
    "workout": ("workout", "gym"),
    "commute": ("commute", "road"),
    "focus": ("focus",),
    "feel good": ("feel good", "happy"),
    "party": ("party",),
    "romance": ("romance", "love"),
    "sad": ("sad",),
    "sleep": ("sleep",),
    "bengali": ("bengali", "bangla"),
}
_MOOD = None


def mood_for(name):
    """Tracks of YouTube Music's own mood playlists (Energize, Relax, Workout...)."""
    global _MOOD
    key = ("mood", name)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < TTL * 4:
        return hit[1]
    out = []
    try:
        if _MOOD is None:
            _MOOD = YTMusic(location="IN")
        words = MOOD_ALIAS.get(name.lower(), (name.lower(),))
        params = None
        for cats in (_MOOD.get_mood_categories() or {}).values():
            for c in cats:
                t = str(c.get("title") or "").lower()
                if any(w in t for w in words):
                    params = c.get("params")
                    break
            if params:
                break
        if params:
            lists = _MOOD.get_mood_playlists(params) or []
            seen = set()
            for pl in lists[: 8 if name.lower() == "bengali" else 4]:
                pid = pl.get("playlistId")
                if not pid:
                    continue
                try:
                    tracks = _MOOD.get_playlist(pid, limit=40).get("tracks") or []
                except Exception:
                    continue
                for t in tracks:
                    n = norm(t)
                    if n and n["videoId"] not in seen:
                        seen.add(n["videoId"])
                        out.append(n)
    except Exception:
        LOG.warning("mood failed", exc_info=True)
    if out:
        _CACHE[key] = (time.time(), out)
    return out


BN_TITLE = re.compile(r"bangla|bengali|bangladesh|\u09ac\u09be\u0982\u09b2\u09be", re.I)


def bangla_playlists():
    """Bangladesh mode: tracks of YouTube Music playlists whose own title says Bangla / Bengali / Bangladesh."""
    key = ("banglapl", 1)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < TTL * 4:
        return hit[1]
    out, seen = [], set()
    try:
        from concurrent.futures import ThreadPoolExecutor
        y = YTMusic(location="BD")
        found = {}
        for q, f in (("Trending Bangladesh", "featured_playlists"), ("Bangla songs", "playlists"),
                     ("Bangladeshi songs", "playlists"), ("Bengali songs", "playlists")):
            try:
                for pl in y.search(q, filter=f, limit=12) or []:
                    pid = pl.get("browseId") or pl.get("playlistId")
                    if pid and BN_TITLE.search(str(pl.get("title") or "")):
                        found.setdefault(pid[2:] if pid.startswith("VL") else pid, pl.get("title"))
            except Exception:
                LOG.warning("playlist search failed", exc_info=True)
        ids = list(found)[:12]

        def grab(pid):
            try:
                return y.get_playlist(pid, limit=40).get("tracks") or []
            except Exception:
                return []

        with ThreadPoolExecutor(max_workers=6) as ex:
            for tracks in ex.map(grab, ids):
                for t in tracks:
                    n = norm(t)
                    if n and n["videoId"] not in seen:
                        seen.add(n["videoId"])
                        out.append(n)
    except Exception:
        LOG.warning("bangla playlists failed", exc_info=True)
    if out:
        _CACHE[key] = (time.time(), out)
    return out


def debug_info():
    info = {"ytmusicapi": YTMusic is not None}
    try:
        y = YTMusic(location="IN")
        info["categories"] = {k: [c.get("title") for c in v] for k, v in (y.get_mood_categories() or {}).items()}
    except Exception as e:
        info["categories_error"] = str(e)[:200]
    info["bengali_tracks"] = len(mood_for("bengali"))
    info["bangla_playlist_tracks"] = len(bangla_playlists())
    try:
        ch = yt().get_charts(country="BD") or {}
        info["bd_chart_keys"] = list(ch.keys())
        info["bd_songs"] = len(items_of(ch.get("songs")))
    except Exception as e:
        info["bd_chart_error"] = str(e)[:200]
    return info


def artist_songs(name):
    """An artist's songs from the artist's own YouTube Music page."""
    key = ("artist", name.lower())
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < TTL * 4:
        return hit[1]
    out, seen = [], set()
    try:
        y = YTMusic(location="IN")
        found = y.search(name, filter="artists", limit=1) or []
        if found:
            art = y.get_artist(found[0]["browseId"]) or {}
            songs = art.get("songs") or {}
            tracks = []
            if songs.get("browseId"):
                try:
                    tracks = y.get_playlist(songs["browseId"], limit=120).get("tracks") or []
                except Exception:
                    tracks = []
            if not tracks:
                tracks = songs.get("results") or []
            for t in tracks:
                if isinstance(t, dict) and not t.get("artists"):
                    t = dict(t, artists=[{"name": art.get("name") or name}])
                n = norm(t)
                if n and n["videoId"] not in seen:
                    seen.add(n["videoId"])
                    out.append(n)
    except Exception:
        LOG.warning("artist failed", exc_info=True)
    if out:
        _CACHE[key] = (time.time(), out)
    return out


def bangla_pool(src, seed=None):
    """Bangladesh mode: only Bangla songs. YouTube Music's own Bengali playlists, else the BD chart filtered by Bengali script."""
    import random
    items = [x for x in bangla_playlists() if 0 < x.get("lengthSeconds", 0) <= 600]
    if not items:
        base, _ = charts_for("BD", "top" if src != "vid" else "vid")
        bn = [x for x in base if re.search(r"[\u0980-\u09ff]", x["title"] + x["author"])]
        items = bn or base
    rnd = random.Random(seed if seed else {"top": 1, "trend": 2, "vid": 3}.get(src, 1))
    items = items[:]
    rnd.shuffle(items)
    return items


REGIONAL = re.compile(r"bollywood|hindi|punjabi|bangla|bengali|desi|indian|bhangra|sufi|ghazal|arijit|[\u0900-\u097f\u0980-\u09ff]", re.I)


def mood_regional(name):
    """YT Music mood playlists whose title is Hindi/Punjabi/Bangla (e.g. 'Bollywood Workout'), for the Mix mode chips."""
    key = ("moodr", name)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < TTL * 4:
        return hit[1]
    out, seen = [], set()
    try:
        y = YTMusic(location="IN")
        words = MOOD_ALIAS.get(name.lower(), (name.lower(),))
        params = None
        for cats in (y.get_mood_categories() or {}).values():
            for c in cats:
                if any(w in str(c.get("title") or "").lower() for w in words):
                    params = c.get("params")
                    break
            if params:
                break
        if params:
            lists = [pl for pl in (y.get_mood_playlists(params) or []) if REGIONAL.search(str(pl.get("title") or ""))]
            from concurrent.futures import ThreadPoolExecutor

            def grab(pl):
                try:
                    return y.get_playlist(pl["playlistId"], limit=50).get("tracks") or []
                except Exception:
                    return []

            with ThreadPoolExecutor(8) as ex:
                for tracks in ex.map(grab, lists[:10]):
                    for t in tracks:
                        n = norm(t)
                        if n and n["videoId"] not in seen:
                            seen.add(n["videoId"])
                            out.append(n)
    except Exception:
        LOG.warning("mood_regional failed", exc_info=True)
    if out:
        _CACHE[key] = (time.time(), out)
    return out


def merged(countries, src):
    if list(countries) == ["BD"]:
        return bangla_pool(src), False
    lists, fb = [], False
    for c in countries:
        items, f = charts_for(c, src)
        if f and len(countries) > 1:
            continue  # that country has no chart of its own (it returned the global one)
        lists.append(items)
        fb = fb or f
    if not lists:
        items, f = charts_for("ZZ", src)
        lists, fb = [items], True
    out, seen = [], set()
    for i in range(max((len(l) for l in lists), default=0)):
        for l in lists:
            if i < len(l) and l[i]["videoId"] not in seen:
                seen.add(l[i]["videoId"])
                out.append(l[i])
    return out, fb


class handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(204, {})

    def do_GET(self):
        p = parse_qs(urlparse(self.path).query)
        src = (p.get("src") or ["top"])[0]
        try:
            page = max(1, int((p.get("page") or ["1"])[0]))
        except ValueError:
            page = 1
        if YTMusic is None:
            return self._send(503, {"error": "ytmusicapi missing"})
        try:
            if src == "debug3":
                out = {}
                for loc in ("IN", "BD", "US"):
                    y = YTMusic(location=loc)
                    row = {}
                    for cats in (y.get_mood_categories() or {}).values():
                        for c in cats:
                            if str(c.get("title")).lower() in ("party", "sad", "workout"):
                                try:
                                    row[c["title"]] = [pl.get("title") for pl in (y.get_mood_playlists(c["params"]) or [])[:12]]
                                except Exception as e:
                                    row[c["title"]] = str(e)[:80]
                    out[loc] = row
                return self._send(200, out)
            if src == "debug2":
                y = YTMusic(location="BD")
                ch = y.get_charts(country="BD") or {}
                info = {"videos": [(v.get("title"), [x.get("name") for x in v.get("artists") or []]) for v in items_of(ch.get("videos"))[:25]],
                        "artists": [(v.get("title"), v.get("browseId")) for v in items_of(ch.get("artists"))[:25]]}
                pls = {}
                for q in ("Bangla songs", "Bangladeshi songs", "Bengali songs"):
                    for f in ("playlists", "featured_playlists"):
                        try:
                            pls[q + "|" + f] = [(p.get("title"), p.get("author"), p.get("browseId")) for p in (y.search(q, filter=f, limit=8) or [])]
                        except Exception as e:
                            pls[q + "|" + f] = str(e)[:100]
                info["playlists"] = pls
                return self._send(200, info)
            if src == "debug":
                return self._send(200, debug_info())
            if src == "radio":
                vid = (p.get("id") or [""])[0]
                items = radio_for(vid) if re.fullmatch(r"[\w-]{11}", vid) else []
            elif src == "artist":
                items = artist_songs((p.get("name") or [""])[0][:80])
                start = (page - 1) * PAGE
                chunk = [dict(x) for x in items[start:start + PAGE]]
                enrich(chunk)
                return self._send(200, chunk)
            elif src == "bn":
                import zlib
                nm = (p.get("name") or ["x"])[0][:30]
                try:
                    sd = int((p.get("seed") or ["0"])[0])
                except ValueError:
                    sd = 0
                items = bangla_pool("top", sd ^ zlib.crc32(nm.encode()))
            elif src == "mood":
                import zlib
                from concurrent.futures import ThreadPoolExecutor
                nm = (p.get("name") or [""])[0][:30]
                ck = ("moodmix", nm)
                hit = _CACHE.get(ck)
                if hit and time.time() - hit[0] < TTL * 4:
                    items = hit[1]
                else:
                    with ThreadPoolExecutor(3) as ex:
                        fs = [ex.submit(mood_regional, nm), ex.submit(bangla_pool, "top", zlib.crc32(nm.encode())), ex.submit(lambda: merged(["IN", "BD"], "top")[0])]
                        parts = []
                        for f in fs:
                            try:
                                parts.append(f.result(timeout=20))
                            except Exception:
                                parts.append([])
                    parts[1] = parts[1][:40]
                    items, seen = [], set()
                    for part in parts:
                        for x in part:
                            if x["videoId"] not in seen and 0 < x.get("lengthSeconds", 0) <= 600:
                                seen.add(x["videoId"])
                                items.append(x)
                    if items:
                        _CACHE[ck] = (time.time(), items)
                import random
                try:
                    sd = int((p.get("seed") or ["0"])[0])
                except ValueError:
                    sd = 0
                items = items[:]
                random.Random(sd ^ zlib.crc32(nm.encode())).shuffle(items)
            elif src in ("top", "trend", "vid"):
                cs = [c for c in (p.get("country") or ["IN,BD"])[0].upper().split(",") if c in ALLOWED] or list(ALLOWED)
                items, _ = merged(cs, src)
            else:
                return self._send(400, {"error": "bad src"})
        except Exception:
            LOG.warning("charts failed", exc_info=True)
            return self._send(502, {"error": "charts failed"})
        if not items:
            return self._send(200, [])
        n = len(items)
        start = ((page - 1) * PAGE) % n
        if (page - 1) * PAGE >= n and src == "radio":
            return self._send(200, [])
        chunk = [dict(x) for x in (items + items)[start:start + PAGE]]
        enrich(chunk)
        self._send(200, chunk)

    def log_message(self, fmt, *args):
        pass
