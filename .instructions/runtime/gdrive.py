"""Zero-dependency private Google Drive OAuth 2.0 (PKCE loopback) and Drive file/Doc downloader.

Secrets & user tokens are NEVER stored inside .instructions/ or git; they live in
~/Library/Application Support/VideoDesk/ with strict 0600 permissions.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import re
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable

from .paths import INSTRUCTIONS_ROOT, atomic_write_json, normalize_text, read_json, state_root

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GOOGLE_DRIVE_API = "https://www.googleapis.com/drive/v3/files"
GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/drive.readonly "
    "https://www.googleapis.com/auth/userinfo.email"
)

_DRIVE_ID_PATTERNS = (
    re.compile(r"/file/d/([A-Za-z0-9_-]{10,})"),
    re.compile(r"/document/d/([A-Za-z0-9_-]{10,})"),
    re.compile(r"[?&]id=([A-Za-z0-9_-]{10,})"),
    re.compile(r"^([A-Za-z0-9_-]{20,})$"),
)


def token_path() -> Path:
    return state_root() / "google_token.json"


def user_client_path() -> Path:
    return state_root() / "google_oauth_client.json"


def downloads_cache_dir() -> Path:
    d = state_root() / "drive_downloads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_oauth_client_path() -> Path | None:
    """Locate Desktop OAuth client JSON without ever shipping secrets in public git."""
    env_p = os.environ.get("VIDEODESK_GOOGLE_CLIENT_FILE", "").strip()
    candidates = [
        Path(env_p).expanduser().resolve() if env_p else None,
        user_client_path(),
        INSTRUCTIONS_ROOT.parent / "google_oauth_client.json",  # App Resources/google_oauth_client.json
        INSTRUCTIONS_ROOT / "google_oauth_client.json",
    ]
    for cand in candidates:
        if cand is not None and cand.is_file():
            return cand
    return None


def load_oauth_client(path: Path | None = None) -> dict[str, str]:
    p = path or find_oauth_client_path()
    if p is None or not p.is_file():
        raise FileNotFoundError(
            "Ingen Google OAuth-klientfil fundet (google_oauth_client.json). "
            "Klik 'Vælg OAuth JSON…' og vælg Desktop-klientfilen fra Google Cloud Console."
        )
    raw = read_json(p)
    block = raw.get("installed") or raw.get("web") or raw
    client_id = str(block.get("client_id") or "").strip()
    client_secret = str(block.get("client_secret") or "").strip()
    if not client_id:
        raise ValueError(f"Ugyldig Google OAuth JSON i {p}: mangler client_id")
    return {"client_id": client_id, "client_secret": client_secret}


def import_oauth_client(source_path: str | Path) -> dict[str, Any]:
    src = Path(source_path).expanduser().resolve()
    parsed = load_oauth_client(src)  # validates schema before copying
    dst = user_client_path()
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o600)
    return {"imported": True, "path": str(dst), "client_id_prefix": parsed["client_id"][:16] + "…"}


def extract_drive_file_id(url_or_id: str) -> str | None:
    text = url_or_id.strip()
    if not text:
        return None
    for pat in _DRIVE_ID_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(1)
    return None


def is_drive_link(value: str) -> bool:
    v = value.strip().lower()
    return ("drive.google.com" in v or "docs.google.com" in v) and extract_drive_file_id(value) is not None


def _http_json(url: str, *, data: dict[str, str] | None = None, headers: dict[str, str] | None = None, timeout: int = 30) -> dict[str, Any]:
    req_headers = {"User-Agent": "VideoDesk/0.3"}
    if headers:
        req_headers.update(headers)
    body = urllib.parse.urlencode(data).encode("utf-8") if data is not None else None
    if body is not None:
        req_headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"Google API fejl ({exc.code}): {detail}") from exc


def load_token() -> dict[str, Any] | None:
    p = token_path()
    if not p.is_file():
        return None
    try:
        return read_json(p)
    except Exception:
        return None


def save_token(token_data: dict[str, Any]) -> None:
    atomic_write_json(token_path(), token_data, mode=0o600)


def logout() -> dict[str, Any]:
    p = token_path()
    if p.exists():
        p.unlink()
    return {"connected": False}


def get_valid_access_token() -> str:
    tok = load_token()
    if not tok:
        raise RuntimeError("Ikke logget ind på Google Drive. Klik 'Forbind Google Drive' først.")

    now = int(time.time())
    expires_at = int(tok.get("expires_at") or 0)
    access_token = str(tok.get("access_token") or "")
    if access_token and expires_at > now + 90:
        return access_token

    refresh_token = str(tok.get("refresh_token") or "")
    if not refresh_token:
        raise RuntimeError("Google Drive-sessionen er udløbet. Klik 'Forbind Google Drive' igen.")

    client = load_oauth_client()
    form = {
        "client_id": client["client_id"],
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }
    if client["client_secret"]:
        form["client_secret"] = client["client_secret"]

    refreshed = _http_json(GOOGLE_TOKEN_URL, data=form)
    tok["access_token"] = refreshed["access_token"]
    tok["expires_at"] = now + int(refreshed.get("expires_in", 3600))
    if refreshed.get("refresh_token"):
        tok["refresh_token"] = refreshed["refresh_token"]
    save_token(tok)
    return str(tok["access_token"])


def status() -> dict[str, Any]:
    client_file = find_oauth_client_path()
    tok = load_token()
    connected = False
    email = None
    needs_relogin = False
    if tok:
        email = tok.get("email")
        if tok.get("refresh_token") or int(tok.get("expires_at") or 0) > int(time.time()) + 60:
            connected = True
        else:
            needs_relogin = True
    return {
        "has_oauth_client": client_file is not None,
        "oauth_client_path": str(client_file) if client_file else None,
        "connected": connected,
        "email": email,
        "needs_relogin": needs_relogin,
    }


def login_interactive(timeout_sec: int = 240) -> dict[str, Any]:
    """Run RFC 7636 PKCE OAuth 2.0 loopback flow in the user's browser (zero Terminal)."""
    client = load_oauth_client()

    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(24)

    result_box: dict[str, Any] = {}
    done_evt = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("state", [""])[0] != state:
                result_box["error"] = "Ugyldig OAuth state-parameter."
                body = "<h2>Login afvist (ugyldig state)</h2><p>Luk fanen og prøv igen fra Video Desk.</p>"
            elif "error" in qs:
                result_box["error"] = qs["error"][0]
                body = f"<h2>Google-login annulleret</h2><p>{qs['error'][0]}</p>"
            elif "code" in qs:
                result_box["code"] = qs["code"][0]
                body = (
                    "<html><meta charset='utf-8'><body style='font-family:-apple-system,sans-serif;padding:40px;'>"
                    "<h2>Google Drive er forbundet til Video Desk</h2>"
                    "<p>Du kan lukke denne fane og vende tilbage til Video Desk.</p>"
                    "</body></html>"
                )
            else:
                result_box["error"] = "Mangler autorisationskode fra Google."
                body = "<h2>Login fejlede</h2><p>Ingen kode modtaget.</p>"

            encoded = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            done_evt.set()

    server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    try:
        auth_params = urllib.parse.urlencode(
            {
                "client_id": client["client_id"],
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": GOOGLE_SCOPES,
                "access_type": "offline",
                "prompt": "consent",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
            }
        )
        webbrowser.open(f"{GOOGLE_AUTH_URL}?{auth_params}")
        if not done_evt.wait(timeout=timeout_sec):
            raise TimeoutError("Google-login udløb uden svar. Prøv igen.")
    finally:
        server.shutdown()
        server.server_close()

    if "error" in result_box:
        raise RuntimeError(f"Google-login fejlede: {result_box['error']}")

    form = {
        "client_id": client["client_id"],
        "code": result_box["code"],
        "code_verifier": verifier,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if client["client_secret"]:
        form["client_secret"] = client["client_secret"]

    tok_resp = _http_json(GOOGLE_TOKEN_URL, data=form)
    access_token = tok_resp["access_token"]
    email = None
    try:
        uinfo = _http_json(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
        email = uinfo.get("email")
    except Exception:
        email = None

    record = {
        "access_token": access_token,
        "refresh_token": tok_resp.get("refresh_token"),
        "expires_at": int(time.time()) + int(tok_resp.get("expires_in", 3600)),
        "scope": tok_resp.get("scope", GOOGLE_SCOPES),
        "email": email,
    }
    save_token(record)
    return {"connected": True, "email": email}


def download_drive_file(
    url_or_id: str,
    *,
    dest_dir: Path | None = None,
    progress_cb: Callable[[int, int | None, str], None] | None = None,
) -> dict[str, Any]:
    """Download a private (or Shared Drive) Google Drive video or Google Doc brief cleanly."""
    file_id = extract_drive_file_id(url_or_id)
    if not file_id:
        raise ValueError(f"Kunne ikke finde et gyldigt Google Drive fil-ID i linket: {url_or_id!r}")

    access_token = get_valid_access_token()
    auth_headers = {"Authorization": f"Bearer {access_token}", "User-Agent": "VideoDesk/0.3"}

    meta_url = f"{GOOGLE_DRIVE_API}/{urllib.parse.quote(file_id)}?fields=id,name,mimeType,size&supportsAllDrives=true"
    meta = _http_json(meta_url, headers=auth_headers)
    raw_name = normalize_text(str(meta.get("name") or f"drive_{file_id}"))
    mime = str(meta.get("mimeType") or "")
    total_bytes = int(meta["size"]) if str(meta.get("size", "")).isdigit() else None

    safe_name = re.sub(r"[/\\:\x00]", "_", raw_name).strip() or f"drive_{file_id}"
    out_root = dest_dir or downloads_cache_dir()
    out_root.mkdir(parents=True, exist_ok=True)

    # Support Google Docs briefs seamlessly via plain-text export
    if mime == "application/vnd.google-apps.document":
        dl_url = f"{GOOGLE_DRIVE_API}/{urllib.parse.quote(file_id)}/export?mimeType=text/plain"
        if not safe_name.lower().endswith(".md"):
            safe_name = f"{safe_name}.md"
    else:
        dl_url = f"{GOOGLE_DRIVE_API}/{urllib.parse.quote(file_id)}?alt=media&supportsAllDrives=true"

    out_path = out_root / f"{file_id[:8]}_{safe_name}"
    tmp_path = out_root / f".{file_id[:8]}_{safe_name}.part"

    req = urllib.request.Request(dl_url, headers=auth_headers)
    downloaded = 0
    last_emit = 0.0
    try:
        with urllib.request.urlopen(req, timeout=3600) as resp, tmp_path.open("wb") as fh:
            if total_bytes is None:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total_bytes = int(cl)
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if progress_cb and (now - last_emit >= 0.4 or (total_bytes and downloaded >= total_bytes)):
                    progress_cb(downloaded, total_bytes, safe_name)
                    last_emit = now
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "file_id": file_id,
        "name": raw_name,
        "mime_type": mime,
        "size_bytes": out_path.stat().st_size,
        "local_path": str(out_path.resolve()),
    }
