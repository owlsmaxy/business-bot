"""
web_app.py - connects the business bot to:
  1. A website chat page          ->  http://localhost:5000/
  2. WhatsApp (via Twilio)        ->  POST /whatsapp
  3. An owner admin page          ->  http://localhost:5000/admin?key=YOUR_KEY

    pip install flask
    set ADMIN_KEY=choose_a_long_secret
    python web_app.py
"""

import hmac
import os
from html import escape
from xml.sax.saxutils import escape as xml_escape

from flask import Flask, Response, jsonify, request

import core

app = Flask(__name__)
ADMIN_KEY = os.getenv("ADMIN_KEY", "")

core.init_db()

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
  <input id="msg" placeholder="Type a message..." autocomplete="off">
  <button id="send">Send</button>
</div>
<script>
let uid = null;
try { uid = localStorage.getItem("uid"); } catch (e) {}
if (!uid) {
  uid = "web-" + Math.random().toString(36).slice(2) + Date.now();
  try { localStorage.setItem("uid", uid); } catch (e) {}
}

const box = document.getElementById("box");
const input = document.getElementById("msg");

function add(text, cls) {
  const div = document.createElement("div");
  div.className = cls;
  div.textContent = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

async function send(text, show) {
  if (show) add(text, "me");
  try {
    const res = await fetch("/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: uid, message: text })
    });
    const data = await res.json();
    add(data.reply, "bot");
  } catch (e) {
    add("Connection problem. Please try again.", "bot");
  }
}

document.getElementById("send").onclick = () => {
  const text = input.value.trim();
  if (text) { input.value = ""; send(text, true); }
};
input.addEventListener("keydown", (e) => { if (e.key === "Enter") document.getElementById("send").click(); });
send("menu", false);
</script>
</body>
</html>"""


@app.route("/")
def home():
    return CHAT_PAGE


@app.route("/chat", methods=["POST"])
def chat():
    body = request.get_json(silent=True) or {}
    user_id = str(body.get("user_id", ""))[:100]
    message = str(body.get("message", ""))[:500]
    if not user_id:
        return jsonify({"reply": "Missing user id."}), 400
    reply = core.handle_message("web", user_id, message)
    return jsonify({"reply": reply.text})


@app.route("/whatsapp", methods=["POST"])
def whatsapp():
    """Twilio sends WhatsApp messages here and expects a small XML reply."""
    sender = request.form.get("From", "")
    message = request.form.get("Body", "")
    reply = core.handle_message("whatsapp", sender, message)
    xml = f"<Response><Message>{xml_escape(reply.text)}</Message></Response>"
    return Response(xml, mimetype="text/xml")


@app.route("/admin")
def admin():
    key = request.args.get("key", "")
    if not ADMIN_KEY or not hmac.compare_digest(key, ADMIN_KEY):
        return "Not allowed. Set ADMIN_KEY, then open /admin?key=YOUR_KEY", 403

    parts = ["<html><head><meta charset='utf-8'><title>Admin</title>"
             "<style>body{font-family:sans-serif;padding:12px}"
             "table{border-collapse:collapse;margin-bottom:24px;font-size:14px}"
             "td,th{border:1px solid #ccc;padding:4px 8px}</style></head><body>"
             "<h2>Business dashboard</h2>"]
    for table in ("orders", "appointments", "callbacks", "customers"):
        rows = core.recent(table)
        parts.append(f"<h3>{table.title()} ({len(rows)})</h3>")
        if not rows:
            parts.append("<p>Nothing yet.</p>")
            continue
        columns = list(rows[0].keys())
        parts.append("<div style='overflow-x:auto'><table><tr>")
        parts.extend(f"<th>{escape(c)}</th>" for c in columns)
        parts.append("</tr>")
        for row in rows:
            parts.append("<tr>")
            parts.extend(f"<td>{escape(str(row[c]))}</td>" for c in columns)
            parts.append("</tr>")
        parts.append("</table></div>")
    parts.append("</body></html>")
    return "".join(parts)


if __name__ == "__main__":
 app.run(host="0.0.0.0",port=5000)