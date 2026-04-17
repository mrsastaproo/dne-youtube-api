from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import yt_dlp
from ytmusicapi import YTMusic
import asyncio
from concurrent.futures import ThreadPoolExecutor
import time
import httpx

app = FastAPI(title="DEN YouTube Music API", version="2.0.0")

# ── CORS: allow Flutter app from any origin ──────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── YouTube Music client (no API key needed) ──────────────────────
ytmusic = YTMusic()
executor = ThreadPoolExecutor(max_workers=4)

# ── Stream URL cache (avoid re-fetching same video) ──────────────
_url_cache: dict = {}
CACHE_TTL = 3600  # 1 hour


def _search_ytmusic(query: str, limit: int = 10):
    """
    Search using YouTube Music's engine — returns actual songs,
    not Bhojpuri covers or random regional uploads.
    """
    try:
        results = ytmusic.search(query, filter="songs", limit=limit)
        songs = []
        for r in results:
            if r.get("resultType") != "song":
                continue
            vid_id = r.get("videoId")
            if not vid_id:
                continue

            # Best quality thumbnail
            thumbnails = r.get("thumbnails", [])
            thumb = thumbnails[-1]["url"] if thumbnails else ""

            # Artist name(s)
            artists = r.get("artists", [])
            artist_name = ", ".join(a.get("name", "") for a in artists)

            # Duration: "3:45" → seconds
            dur_text = r.get("duration", "0:00") or "0:00"
            try:
                parts = dur_text.split(":")
                dur_sec = int(parts[-2]) * 60 + int(parts[-1]) if len(parts) >= 2 else 0
            except Exception:
                dur_sec = 0

            songs.append({
                "id": vid_id,
                "title": r.get("title", ""),
                "artist": artist_name,
                "album": (r.get("album") or {}).get("name", ""),
                "duration": float(dur_sec),
                "thumbnail": thumb,
                "youtubeUrl": f"https://youtube.com/watch?v={vid_id}",
            })
        return songs
    except Exception as e:
        print(f"[SEARCH] Error: {e}")
        return []


def _get_stream_info(video_id: str) -> dict:
    """Extract best audio stream info using yt-dlp with 1hr cache."""
    cached = _url_cache.get(video_id)
    if cached:
        info, ts = cached
        if time.time() - ts < CACHE_TTL:
            return info

    ydl_opts = {
        # Prefer m4a (AAC) — plays on every Android without codec issues.
        # Fall back to any best audio if m4a isn't available.
        "format": "bestaudio[ext=m4a]/bestaudio[acodec=aac]/bestaudio",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        # Use Android YouTube Music client — bypasses "Sign in to confirm
        # you're not a bot" that blocks web/desktop clients on datacenter IPs.
        "extractor_args": {
            "youtube": {
                "player_client": ["android_music", "android"],
            }
        },
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            raw = ydl.extract_info(
                f"https://youtube.com/watch?v={video_id}",
                download=False,
            )
            url  = raw.get("url", "")
            mime = raw.get("ext", "mp4")
            if url:
                result = {"url": url, "mime": f"audio/{mime}"}
                _url_cache[video_id] = (result, time.time())
                return result
    except Exception as e:
        print(f"[STREAM] yt-dlp error for {video_id}: {e}")
    return {}


# ── ENDPOINTS ────────────────────────────────────────────────────

@app.get("/")
async def root():
    return {"status": "ok", "service": "DEN YouTube Music API", "version": "2.0.0"}


@app.get("/ping")
@app.head("/ping")
async def ping():
    """UptimeRobot pings this every 5 min to prevent HF Space sleeping."""
    return {"pong": True}


@app.get("/search")
async def search(
    q: str = Query(..., description="Song name to search"),
    limit: int = Query(10, ge=1, le=20),
):
    """
    Search YouTube Music. Returns properly ranked songs via ytmusicapi.
    Much more accurate than raw YouTube search.
    """
    loop = asyncio.get_event_loop()
    results = await loop.run_in_executor(executor, _search_ytmusic, q, limit)
    return {"results": results, "query": q}


@app.get("/stream")
async def stream(
    request: Request,
    id: str = Query(..., description="YouTube video ID"),
    proxy: bool = Query(False, description="Set true to proxy audio bytes through server"),
):
    """
    Audio stream for a YouTube video.

    Default (proxy=false): returns JSON {"url": "..."} — fast but the CDN
    URL is tied to the server IP, which can cause 403 on the phone.

    With proxy=true: the server fetches the audio from YouTube and streams
    the bytes directly to the client. Eliminates IP-mismatch 403s entirely.
    Use this when direct URLs fail.
    """
    loop = asyncio.get_event_loop()
    info = await loop.run_in_executor(executor, _get_stream_info, id)
    if not info:
        raise HTTPException(status_code=404, detail="Could not extract stream URL")

    cdn_url  = info["url"]
    mime     = info.get("mime", "audio/mp4")

    if not proxy:
        return {"url": cdn_url, "id": id, "mime": mime}

    # ── Proxy mode: stream bytes through this server ─────────────────
    # ExoPlayer connects to HF Space (stable HTTPS), HF Space fetches
    # from YouTube. No IP mismatch → no 403.
    range_header = request.headers.get("Range", "")
    req_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 11; Pixel 5) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Mobile Safari/537.36"
        ),
    }
    if range_header:
        req_headers["Range"] = range_header

    async def _iter(client: httpx.AsyncClient):
        async with client.stream("GET", cdn_url, headers=req_headers) as resp:
            async for chunk in resp.aiter_bytes(chunk_size=65536):
                yield chunk

    client   = httpx.AsyncClient(timeout=30, follow_redirects=True)
    status   = 206 if range_header else 200
    return StreamingResponse(
        _iter(client),
        status_code=status,
        media_type=mime,
        headers={"Accept-Ranges": "bytes"},
    )
