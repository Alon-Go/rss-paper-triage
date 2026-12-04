#!/usr/bin/env python3
"""YouTube publishing (optional): the morning brief lands in a private playlist
you can play from the YouTube app on your phone.

YouTube rejects bare audio, so ffmpeg wraps the MP3 in a 25-fps still-colour
video (see VIDEO_ENCODE: 1-fps uploads stall in the YouTube player at 1:00). Uploads are PRIVATE by default (settings youtube.privacy may be
"unlisted"). Each MP3 is uploaded once (data/youtube_uploads.json); a failed
playlist step is retried next time without re-uploading.

One-time setup (details in HOWTO.md, ~10 minutes, in a browser):
1. console.cloud.google.com -> new project -> enable "YouTube Data API v3".
2. OAuth consent screen: External; add your Google account as a test user;
   then PUBLISH the app ("In production"). In "Testing" status Google expires
   the refresh token after 7 days and the daily upload stops.
3. Credentials -> Create OAuth client ID -> Desktop app -> download the JSON.
4. rss-triage youtube-auth --client-secret path/to/client_secret.json
   (opens a browser; saves GOOGLE_OAUTH_CLIENT_ID / _SECRET /
   GOOGLE_YOUTUBE_REFRESH_TOKEN to .env, creates the private playlist, and
   turns youtube.enabled on in config/settings.json). Delete the JSON after.

Commands:
    rss-triage youtube-auth --client-secret client_secret.json [--playlist "Research Briefs"]
    rss-triage youtube-check
"""
from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import secrets
import subprocess
import tempfile
import threading
import urllib.parse
import webbrowser
from datetime import date
from pathlib import Path

import requests

from . import config

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPE = "https://www.googleapis.com/auth/youtube"   # youtube.upload alone can't add playlist items
STATE_PATH = config.DATA_DIR / "youtube_uploads.json"


def configured() -> str | None:
    y = config.settings()["youtube"]
    if not y["enabled"]:
        return "disabled in config/settings.json (youtube.enabled)"
    for key in ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "GOOGLE_YOUTUBE_REFRESH_TOKEN"):
        if not config.env(key):
            return f"{key} missing in .env (run rss-triage youtube-auth)"
    if not y["playlist_id"]:
        return "youtube.playlist_id not set (run rss-triage youtube-auth)"
    return None


def access_token() -> str:
    r = requests.post(TOKEN_URL, timeout=30, data={
        "client_id": config.env("GOOGLE_OAUTH_CLIENT_ID"),
        "client_secret": config.env("GOOGLE_OAUTH_CLIENT_SECRET"),
        "refresh_token": config.env("GOOGLE_YOUTUBE_REFRESH_TOKEN"),
        "grant_type": "refresh_token"})
    if r.status_code != 200:
        hint = " (token expired or revoked: re-run rss-triage youtube-auth; publish the OAuth app to stop 7-day expiry)" \
            if "invalid_grant" in r.text else ""
        raise RuntimeError(f"token refresh {r.status_code}: {r.text[:200]}{hint}")
    return r.json()["access_token"]


# ------------------------------------------------------------------ auth flow

def _client_from(path: Path | None) -> tuple[str, str]:
    if path:
        data = json.loads(path.read_text(encoding="utf-8"))
        c = data.get("installed") or data.get("web") or {}
        return c["client_id"], c["client_secret"]
    cid, sec = config.env("GOOGLE_OAUTH_CLIENT_ID"), config.env("GOOGLE_OAUTH_CLIENT_SECRET")
    if not (cid and sec):
        raise SystemExit("Pass --client-secret <downloaded JSON>, or set GOOGLE_OAUTH_CLIENT_ID/_SECRET in .env.")
    return cid, sec


def oauth_refresh_token(client_id: str, client_secret: str) -> str:
    """Installed-app OAuth with a loopback redirect (no extra libraries)."""
    state = secrets.token_urlsafe(16)
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                result["code"] = q.get("code", [""])[0]
                result["error"] = q.get("error", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<p>Done. You can close this tab and return to the terminal.</p>")

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state})
    print(f"Opening your browser to sign in with the Google account that owns the YouTube channel.\n"
          f"If it doesn't open, visit:\n{url}\n")
    webbrowser.open(url)

    def serve():
        import time
        deadline = time.time() + 300
        while not result and time.time() < deadline:   # ignore stray requests (favicon) until the redirect
            server.timeout = max(1.0, deadline - time.time())
            server.handle_request()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    t.join(timeout=310)
    server.server_close()
    if not result.get("code"):
        raise SystemExit(f"No authorization code received ({result.get('error') or 'timed out after 5 min'}).")
    r = requests.post(TOKEN_URL, timeout=30, data={
        "code": result["code"], "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": redirect, "grant_type": "authorization_code"})
    r.raise_for_status()
    token = r.json().get("refresh_token")
    if not token:
        raise SystemExit("Google returned no refresh token. Remove the app's access at "
                         "https://myaccount.google.com/permissions and run youtube-auth again.")
    return token


def create_playlist(title: str, privacy: str) -> str:
    r = requests.post(f"{API}/playlists", params={"part": "snippet,status"}, timeout=60,
                      headers={"Authorization": f"Bearer {access_token()}"},
                      json={"snippet": {"title": title, "description": "Daily research audio briefs (rss-paper-triage)"},
                            "status": {"privacyStatus": privacy}})
    if r.status_code != 200:
        raise RuntimeError(f"create playlist {r.status_code}: {r.text[:300]}")
    return r.json()["id"]


def check() -> str | None:
    try:
        r = requests.get(f"{API}/channels", params={"part": "id", "mine": "true"}, timeout=30,
                         headers={"Authorization": f"Bearer {access_token()}"})
    except Exception as e:  # noqa: BLE001
        return str(e)[:300]
    if r.status_code != 200:
        return f"channels {r.status_code}: {r.text[:200]}"
    if not r.json().get("items"):
        return "this Google account has no YouTube channel; create one at youtube.com first"
    return None


# ------------------------------------------------------------------ publish

# Video encoding for the upload. Was 1 fps with x264's default GOP (a keyframe every 1-4 min): from
# ~2026-11-30 YouTube's player stopped such videos at 0:59-1:00 although they processed at full length.
# 25 fps + a keyframe every 2 s matches YouTube's upload spec; the colour source stays 1 fps and ffmpeg
# duplicates frames on output, which costs little with -tune stillimage (~25 MB for 12 min).
VIDEO_ENCODE = ["-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-r", "25", "-g", "50",
                "-movflags", "+faststart"]


def _seconds(mp3: Path) -> str:
    return subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp3)],
                          check=True, capture_output=True, text=True).stdout.strip()


def render_mp4(mp3: Path) -> Path:
    out = Path(tempfile.gettempdir()) / (mp3.stem + ".mp4")
    color = config.settings()["youtube"]["color"]
    # explicit -t: -shortest overshoots with a looped low-fps image
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"color=c={color}:s=1280x720:r=1", "-i", str(mp3), "-map", "0:v", "-map", "1:a",
                    *VIDEO_ENCODE, "-c:a", "aac", "-b:a", "128k", "-t", _seconds(mp3), str(out)],
                   check=True, capture_output=True)
    return out


def _clean(s: str, limit: int) -> str:
    return (s or "").replace("<", "(").replace(">", ")").strip()[:limit]


def upload(mp4: Path, title: str, description: str, token: str) -> str:
    meta = {"snippet": {"title": _clean(title, 100), "description": _clean(description, 5000), "categoryId": "27"},
            "status": {"privacyStatus": config.settings()["youtube"]["privacy"], "selfDeclaredMadeForKids": False}}
    size = mp4.stat().st_size
    r = requests.post(UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"}, json=meta, timeout=60,
                      headers={"Authorization": f"Bearer {token}", "X-Upload-Content-Type": "video/mp4",
                               "X-Upload-Content-Length": str(size)})
    if r.status_code != 200 or "Location" not in r.headers:
        raise RuntimeError(f"upload init {r.status_code}: {r.text[:300]}")
    with open(mp4, "rb") as f:
        r2 = requests.put(r.headers["Location"], data=f, timeout=900,
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4",
                                   "Content-Length": str(size)})
    if r2.status_code not in (200, 201):
        raise RuntimeError(f"upload {r2.status_code}: {r2.text[:300]}")
    return r2.json()["id"]


def add_to_playlist(video_id: str, playlist_id: str, token: str) -> None:
    body = {"snippet": {"playlistId": playlist_id, "position": 0,
                        "resourceId": {"kind": "youtube#video", "videoId": video_id}}}
    r = requests.post(f"{API}/playlistItems", params={"part": "snippet"}, json=body, timeout=60,
                      headers={"Authorization": f"Bearer {token}"})
    if r.status_code == 400:   # playlist not manually sorted: append instead of newest-on-top
        body["snippet"].pop("position")
        r = requests.post(f"{API}/playlistItems", params={"part": "snippet"}, json=body, timeout=60,
                          headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:
        raise RuntimeError(f"playlistItems {r.status_code}: {r.text[:300]}")


def publish(mp3, title: str, description: str) -> tuple[str | None, str | None]:
    """(url, error). Never raises."""
    mp3 = Path(mp3)
    why = configured()
    if why:
        return None, why
    playlist = config.settings()["youtube"]["playlist_id"]
    state = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
    key = f"{mp3.name}:{hashlib.sha256(mp3.read_bytes()).hexdigest()[:16]}"
    rec = state.get(key)
    if rec and rec.get("in_playlist"):
        return rec["url"], None
    try:
        token = access_token()
        if not rec:
            mp4 = render_mp4(mp3)
            try:
                vid = upload(mp4, title, description, token)
            finally:
                mp4.unlink(missing_ok=True)
            rec = state[key] = {"video_id": vid, "date": date.today().isoformat(), "in_playlist": False,
                                "url": f"https://www.youtube.com/watch?v={vid}&list={playlist}"}
            STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
        add_to_playlist(rec["video_id"], playlist, token)
        rec["in_playlist"] = True
        STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
        return rec["url"], None
    except Exception as e:  # noqa: BLE001
        return None, str(e)[:300]


# ------------------------------------------------------------------ CLI

def add_auth_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--client-secret", type=Path, default=None, help="OAuth client JSON downloaded from Google Cloud")
    parser.add_argument("--playlist", default="Research Briefs", help="name of the playlist to create")
    parser.add_argument("--privacy", choices=["private", "unlisted"], default="private")


def run_auth(args: argparse.Namespace) -> int:
    config.ensure_data_dirs()
    cid, sec = _client_from(args.client_secret)
    token = oauth_refresh_token(cid, sec)
    config.set_env_var("GOOGLE_OAUTH_CLIENT_ID", cid)
    config.set_env_var("GOOGLE_OAUTH_CLIENT_SECRET", sec)
    config.set_env_var("GOOGLE_YOUTUBE_REFRESH_TOKEN", token)
    print("Saved the Google OAuth client and refresh token to .env.")
    err = check()
    if err:
        print(f"Signed in, but: {err}")
        return 1
    playlist = config.settings()["youtube"]["playlist_id"]
    if not playlist:
        playlist = create_playlist(args.playlist, args.privacy)
        print(f"Created {args.privacy} playlist '{args.playlist}': https://www.youtube.com/playlist?list={playlist}")
    config.save_settings({"youtube": {"enabled": True, "playlist_id": playlist, "privacy": args.privacy}})
    print("YouTube publishing is on (config/settings.json). "
          + (f"You can now delete {args.client_secret}." if args.client_secret else ""))
    return 0


def run_check(args: argparse.Namespace) -> int:
    why = configured()
    if why:
        print(f"YouTube not configured: {why}")
        return 1
    err = check()
    print(err or "YouTube OK: token valid, channel found.")
    return 1 if err else 0


def add_check_arguments(parser: argparse.ArgumentParser) -> None:
    pass
