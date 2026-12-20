"""
web_app.py - connects Maxi to the outside world:

  1. Website chat page   GET  /            (and POST /session, POST /chat, GET /history)
  2. WhatsApp (Twilio)   POST /whatsapp    (signature-checked)
  3. Owner dashboard     GET  /admin       (login form, cookie - no key in the URL)
  4. Health check        GET  /healthz     (for Render and uptime pingers)

Run locally:   python web_app.py
Run on Render: gunicorn web_app:app --workers 1 --threads 4 --timeout 60
(one worker on purpose: rate limits and the alert throttle live in memory)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import threading
import time
from collections import defaultdict, deque
from html import escape
from xml.sax.saxutils import escape as xml_escape

from flask import Flask, Response, jsonify, make_response, redirect, request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.middleware.proxy_fix import ProxyFix

import alerts
import businesses
import core
import router
import storage
from transcribe import TranscriptionError, get_transcriber
import vault
from config import settings
from quota import get_quota

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
# Render sits behind a proxy: trust its headers so request.url / the client IP are the real ones.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

vault.check()      # stop at start-up, with a clear message, if the keys are missing
core.init_db()
try:
    storage.prune_old()
except Exception as exc:  # noqa: BLE001 - housekeeping must not stop the app
    print("chat clean-up skipped:", type(exc).__name__)

ADMIN_COOKIE = "maxi_admin"
ADMIN_MAX_AGE = 8 * 3600
_admin_signer = URLSafeTimedSerializer(settings.secret_key or "unset", salt="maxi-admin")


# ---------- tiny in-memory rate limiter ----------
class _Limiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window: float) -> bool:
        now = time.time()
        with self._lock:
            if len(self._hits) > 5000:
                for k in [k for k, q in self._hits.items() if not q or now - q[-1] > window]:
                    self._hits.pop(k, None)
            q = self._hits[key]
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True


limiter = _Limiter()


def _ip() -> str:
    return request.remote_addr or "unknown"


# ---------- CORS (only for sites you list in CORS_ORIGINS) ----------
@app.before_request
def _preflight():
    if request.method == "OPTIONS":
        return _cors(Response(status=204))
    return None


@app.after_request
def _headers(resp: Response) -> Response:
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.path.startswith("/admin"):
        resp.headers["Cache-Control"] = "no-store"
    return _cors(resp)


def _cors(resp: Response) -> Response:
    origin = (request.headers.get("Origin") or "").rstrip("/")
    if origin and origin in settings.cors_origins:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Vary"] = "Origin"
    return resp


# ---------- website chat ----------
CHAT_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chat with us</title>
<style>
  body { font-family: sans-serif; max-width: 500px; margin: 0 auto; padding: 12px; }
  #box { border: 1px solid #ccc; border-radius: 8px; height: 70vh; overflow-y: auto; padding: 8px; }
  .me, .bot { margin: 6px 0; padding: 8px 10px; border-radius: 10px; white-space: pre-wrap; max-width: 85%; }
  .me { background: #d9f2d9; margin-left: auto; }
  .bot { background: #eee; }
  #row { display: flex; gap: 6px; margin-top: 8px; }
  #msg { flex: 1; padding: 10px; font-size: 16px; }
  button { padding: 10px 16px; font-size: 16px; }
</style>
</head>
<body>
<h3>Chat with us</h3>
<div id="box"></div>
<div id="row">
  <input id="msg" placeholder="Type a message..." autocomplete="off" maxlength="500">
  <button id="send">Send</button>
</div>
<script>
const KEY = "maxi_uid";
let uid = null;
try { uid = localStorage.getItem(KEY); } catch (e) {}

const box = document.getElementById("box");
const input = document.getElementById("msg");

function add(text, cls) {
  const div = document.createElement("div");
  div.className = cls;
  div.textContent = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

async function newSession() {
  const res = await fetch("/session", { method: "POST" });
  const data = await res.json();
  uid = data.user_id;
  try { localStorage.setItem(KEY, uid); } catch (e) {}
}

async function post(text, silent) {
  return fetch("/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: uid, message: text, silent: !!silent })
  });
}

async function send(text, show, silent) {
  if (show) add(text, "me");
  try {
    if (!uid) await newSession();
    let res = await post(text, silent);
    if (res.status === 401) { await newSession(); res = await post(text, silent); }
    const data = await res.json();
    add(data.reply || "Something went wrong. Please try again.", "bot");
  } catch (e) {
    add("Connection problem. Please try again.", "bot");
  }
}

async function start() {
  try {
    if (uid) {
      const res = await fetch("/history?user_id=" + encodeURIComponent(uid));
      if (res.ok) {
        const data = await res.json();
        if (data.messages.length) {
          data.messages.forEach(m => add(m.text, m.role === "user" ? "me" : "bot"));
          return;
        }
      } else if (res.status === 401) { uid = null; }
    }
  } catch (e) {}
  send("menu", false, true);
}

document.getElementById("send").onclick = () => {
  const text = input.value.trim();
  if (text) { input.value = ""; send(text, true, false); }
};
input.addEventListener("keydown", (e) => { if (e.key === "Enter") document.getElementById("send").click(); });
start();
</script>
</body>
</html>"""


@app.route("/")
def home():
    return CHAT_PAGE


@app.route("/healthz")
def healthz():
    return "ok"


@app.route("/session", methods=["POST"])
def session():
    """Hands the browser a signed, unguessable id. Chats and history hang off it."""
    if not limiter.allow(f"session:{_ip()}", 20, 3600):
        return jsonify({"error": "too_many"}), 429
    return jsonify({"user_id": vault.new_session_id()})


@app.route("/chat", methods=["POST"])
def chat():
    body = request.get_json(silent=True) or {}
    business_id = str(body.get("business_id", "")).strip()[:40] or None
    user_id = str(body.get("user_id", ""))[:120]
    message = str(body.get("message", ""))[:500]
    if not vault.valid_session_id(user_id):
        return jsonify({"error": "bad_session", "reply": "Starting a new chat..."}), 401
    if not limiter.allow(f"ip:{_ip()}", 60, 60) or not limiter.allow(f"uid:{user_id}", 15, 60):
        return jsonify({"reply": "You are sending messages too fast. Please wait a moment."}), 429
    try:
        routed = router.respond("web", user_id, message, record_user=not body.get("silent"), business_id=business_id)
    except ValueError:
        return jsonify({"error": "unknown_business"}), 404
    return jsonify({"reply": routed.text})


@app.route("/history")
def history():
    user_id = request.args.get("user_id", "")[:120]
    business_id = request.args.get("business_id", "")[:40] or None
    if not vault.valid_session_id(user_id):
        return jsonify({"error": "bad_session", "messages": []}), 401
    if not limiter.allow(f"hist:{_ip()}", 30, 60):
        return jsonify({"messages": []}), 429
    try:
        businesses.registry.resolve(business_id)
    except ValueError:
        return jsonify({"error": "unknown_business", "messages": []}), 404
    rows = storage.history(router.scoped_channel("web", business_id), user_id, 50)
    return jsonify({"messages": [{"role": r["role"], "text": r["text"]} for r in rows]})


@app.route("/forget", methods=["POST"])
def forget():
    """Lets a customer delete their own chat history."""
    body = request.get_json(silent=True) or {}
    user_id = str(body.get("user_id", ""))[:120]
    business_id = str(body.get("business_id", "")).strip()[:40] or None
    if not vault.valid_session_id(user_id):
        return jsonify({"error": "bad_session"}), 401
    try:
        businesses.registry.resolve(business_id)
    except ValueError:
        return jsonify({"error": "unknown_business"}), 404
    storage.forget(router.scoped_channel("web", business_id), user_id)
    return jsonify({"ok": True})


@app.route("/transcribe", methods=["POST"])
def transcribe_voice():
    """Transcribe one short voice note locally when voice support is available."""
    if not settings.voice_enabled:
        return jsonify({"error": "voice_disabled", "message": "Voice input is not enabled."}), 503
    upload = request.files.get("audio")
    if upload is None or not upload.filename:
        return jsonify({"error": "missing_audio", "message": "Attach an audio file."}), 400
    suffix = ".oga"
    if "." in upload.filename:
        suffix = "." + upload.filename.rsplit(".", 1)[1].lower()[:8]
    try:
        result = get_transcriber().transcribe_bytes(upload.read(), suffix=suffix)
    except TranscriptionError as exc:
        return jsonify({"error": "transcription_failed", "message": str(exc)}), 503
    return jsonify({"text": result.text, "duration_seconds": result.duration_seconds})


# ---------- WhatsApp via Twilio ----------
def _twilio_signature_ok(token: str) -> bool:
    """Twilio signs every request. Without this check anyone could forge messages."""
    given = request.headers.get("X-Twilio-Signature", "")
    payload = request.url + "".join(k + v for k, v in sorted(request.form.items()))
    digest = hmac.new(token.encode(), payload.encode(), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode()
    return hmac.compare_digest(expected.encode(), given.encode("utf-8", "ignore"))


@app.route("/whatsapp", methods=["POST"])
def whatsapp():
    """Twilio sends WhatsApp messages here and expects a small XML reply."""
    token = settings.twilio_auth_token
    if not token:
        return Response("WhatsApp is not set up yet.", status=503)
    if not _twilio_signature_ok(token):
        return Response("Forbidden", status=403)
    sender = request.form.get("From", "")[:60]
    message = request.form.get("Body", "")[:1000]
    if not limiter.allow(f"wa:{sender}", 20, 60):
        text = "You are sending messages too fast. Please wait a moment."
    else:
        text = router.respond("whatsapp", sender, message).text
    return Response(f"<Response><Message>{xml_escape(text)}</Message></Response>", mimetype="text/xml")


# ---------- owner dashboard ----------
_PAGE_STYLE = (
    "body{font-family:sans-serif;padding:12px;max-width:1100px;margin:0 auto}"
    "table{border-collapse:collapse;margin-bottom:24px;font-size:14px}"
    "td,th{border:1px solid #ccc;padding:4px 8px;vertical-align:top}"
    ".pill{padding:2px 8px;border-radius:10px;background:#eee}"
    ".open{background:#ffe0b3}.ok{background:#d9f2d9}"
    "pre{white-space:pre-wrap;margin:0;font-family:inherit}"
)


def _admin_ok() -> bool:
    token = request.cookies.get(ADMIN_COOKIE, "")
    try:
        return _admin_signer.loads(token, max_age=ADMIN_MAX_AGE) == "admin"
    except BadSignature:
        return False


def _login_page(message: str = "") -> str:
    return (
        f"<html><head><meta charset='utf-8'><title>Admin login</title><style>{_PAGE_STYLE}</style></head>"
        f"<body><h2>Owner login</h2><p>{escape(message)}</p>"
        "<form method='post' action='/admin/login'>"
        "<input type='password' name='key' placeholder='Admin key' autofocus style='padding:8px'> "
        "<button style='padding:8px 14px'>Log in</button></form></body></html>"
    )


@app.route("/admin")
def admin():
    if not _admin_ok():
        note = "" if settings.admin_key else "ADMIN_KEY is not set on the server."
        return _login_page(note), 401

    channels = alerts.channels_configured()
    stats = get_quota().stats()
    parts = [
        f"<html><head><meta charset='utf-8'><title>Admin</title><style>{_PAGE_STYLE}</style></head><body>",
        "<h2>Business dashboard</h2>",
        "<form method='post' action='/admin/logout'><button>Log out</button></form>",
        "<p>Alert channels: "
        + " ".join(
            f"<span class='pill {'ok' if on else ''}'>{escape(n)}: {'on' if on else 'off'}</span>"
            for n, on in channels.items()
        )
        + f"<br>Free AI today: {stats['global_used']}/{stats['global_cap']} calls, "
        f"{stats['customers_today']} customers</p>",
        f"<h3>Alerts ({alerts.open_count()} open)</h3>",
    ]
    rows = alerts.list_alerts(100)
    if not rows:
        parts.append("<p>Nothing yet.</p>")
    else:
        parts.append("<div style='overflow-x:auto'><table><tr><th>When</th><th>Kind</th><th>Details</th>"
                     "<th>Sent to</th><th>Status</th></tr>")
        for r in rows:
            done = (
                "done" if r["status"] == "done"
                else f"<form method='post' action='/admin/alerts/{int(r['id'])}/done'>"
                     "<button>Mark done</button></form>"
            )
            parts.append(
                f"<tr><td>{escape(str(r['created']))}</td><td>{escape(str(r['kind']))}</td>"
                f"<td><pre>{escape(r['text'])}</pre></td><td>{escape(str(r['delivered']))}</td>"
                f"<td class='{'open' if r['status'] == 'open' else ''}'>{done}</td></tr>"
            )
        parts.append("</table></div>")

    for table in ("orders", "appointments", "callbacks", "customers"):
        data = core.recent(table)
        parts.append(f"<h3>{table.title()} ({len(data)})</h3>")
        if not data:
            parts.append("<p>Nothing yet.</p>")
            continue
        columns = [c for c in data[0].keys() if c != "user_key"]
        parts.append("<div style='overflow-x:auto'><table><tr>")
        parts.extend(f"<th>{escape(c)}</th>" for c in columns)
        parts.append("</tr>")
        for row in data:
            parts.append("<tr>")
            parts.extend(f"<td>{escape(str(row[c]))}</td>" for c in columns)
            parts.append("</tr>")
        parts.append("</table></div>")
    parts.append("</body></html>")
    return "".join(parts)


@app.route("/admin/login", methods=["POST"])
def admin_login():
    if not limiter.allow(f"login:{_ip()}", 5, 600):
        return _login_page("Too many attempts. Try again in a few minutes."), 429
    given = request.form.get("key", "").encode("utf-8", "ignore")
    wanted = settings.admin_key.encode("utf-8", "ignore")
    if not wanted or not hmac.compare_digest(given, wanted):
        return _login_page("Wrong key."), 403
    resp = make_response(redirect("/admin"))
    resp.set_cookie(
        ADMIN_COOKIE, _admin_signer.dumps("admin"), max_age=ADMIN_MAX_AGE,
        httponly=True, samesite="Strict", secure=request.is_secure,
    )
    return resp


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    resp = make_response(redirect("/admin"))
    resp.delete_cookie(ADMIN_COOKIE)
    return resp


@app.route("/admin/alerts/<int:alert_id>/done", methods=["POST"])
def admin_alert_done(alert_id: int):
    if not _admin_ok():
        return _login_page(), 401
    alerts.mark_done(alert_id)
    return redirect("/admin")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")))
