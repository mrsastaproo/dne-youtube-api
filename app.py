import os
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import yt_dlp
from ytmusicapi import YTMusic
import asyncio
from concurrent.futures import ThreadPoolExecutor
import time
import httpx
import uvicorn

app = FastAPI(title="DEN Music Engine", version="3.0.0")

# ── CORS ─────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ytmusic = YTMusic()
executor = ThreadPoolExecutor(max_workers=6)
_url_cache: dict = {}
CACHE_TTL = 3600 

# ── PIPED INSTANCES (Used if direct extraction is blocked) ───────
PIPED_INSTANCES = [
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.adminforge.de",
    "https://pipedapi.astre.me",
    "https://pipedapi.drgns.space",
    "https://api.piped.privacydev.net",
]

def _search_ytmusic(query: str, limit: int = 10):
    try:
        results = ytmusic.search(query, filter="songs", limit=limit)
        songs = []
        for r in results:
            if r.get("resultType") != "song": continue
            vid_id = r.get("videoId")
            if not vid_id: continue
            
            thumbnails = r.get("thumbnails", [])
            thumb = thumbnails[-1]["url"] if thumbnails else ""
            artists = r.get("artists", [])
            artist_name = ", ".join(a.get("name", "") for a in artists)
            dur_text = r.get("duration", "0:00") or "0:00"
            try:
                parts = dur_text.split(":")
                dur_sec = int(parts[-2]) * 60 + int(parts[-1]) if len(parts) >= 2 else 0
            except: dur_sec = 0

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
        print(f"[SEARCH ERROR] {e}")
        return []

def _get_piped(video_id: str):
    with httpx.Client(timeout=10, follow_redirects=True) as client:
        for instance in PIPED_INSTANCES:
            try:
                r = client.get(f"{instance}/streams/{video_id}")
                if r.status_code != 200: continue
                data = r.json()
                streams = data.get("audioStreams", [])
                if not streams: continue
                best = sorted(streams, key=lambda s: s.get("bitrate", 0), reverse=True)[0]
                return {"url": best.get("url"), "mime": best.get("mimeType", "audio/mp4")}
            except: continue
    return None

def _get_stream(video_id: str):
    cached = _url_cache.get(video_id)
    if cached and (time.time() - cached[1] < CACHE_TTL): return cached[0]

    opts = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "extractor_args": {"youtube": {"player_client": ["ios", "android", "web"]}},
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            raw = ydl.extract_info(f"https://youtube.com/watch?v={video_id}", download=False)
            res = {"url": raw["url"], "mime": "audio/mp4"}
            _url_cache[video_id] = (res, time.time())
            return res
    except Exception as e:
        print(f"[YTDLP ERROR] {e}. Trying Piped...")
        res = _get_piped(video_id)
        if res: _url_cache[video_id] = (res, time.time())
        return res

@app.get("/")
def home(): return {"status": "online", "engine": "DEN Music Engine v3"}

@app.get("/search")
async def search(q: str, limit: int = 10):
    loop = asyncio.get_event_loop()
    results = await loop.run_in_executor(executor, _search_ytmusic, q, limit)
    return {"results": results}

@app.get("/stream")
async def stream(id: str, proxy: bool = False):
    loop = asyncio.get_event_loop()
    info = await loop.run_in_executor(executor, _get_stream, id)
    if not info: raise HTTPException(status_code=404, detail="Stream not found")
    
    if not proxy: return {"url": info["url"], "mime": info["mime"]}

    # Proxy mode for blocked networks
    async def _iter():
        async with httpx.AsyncClient(timeout=20) as client:
            async with client.stream("GET", info["url"], headers={"User-Agent": "Mozilla/5.0"}) as r:
                async for chunk in r.aiter_bytes(65536): yield chunk
    return StreamingResponse(_iter(), media_type=info["mime"])

if __name__ == "__main__":
    # Get port from Render/HF environment or default to 8000
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)

