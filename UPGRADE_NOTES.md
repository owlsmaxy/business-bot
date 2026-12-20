# Maxi upgrade notes

## New files
db.py, vault.py, alerts.py, router.py, tests/test_upgrade.py, env_additions.txt

## Changed files (replace yours)
config.py, core.py, storage.py, quota.py, web_app.py, answer_engine.py, ai_gemini.py, requirements.txt
Unchanged: faq_store.py, intents.py, matcher.py, text_norm.py, transcribe.py, faq.json, business_profile.json

## Render (free) setup
The repository includes [render.yaml](./render.yaml) as a deploy blueprint. Review
the service name and set the `sync: false` secrets in Render before creating the
service.

1. Supabase (free): New project -> Connect -> copy the "Session pooler" connection string -> DATABASE_URL.
2. Render -> Web Service from your GitHub repo.
   Build command:  pip install -r requirements.txt
   Start command:  gunicorn web_app:app --workers 1 --threads 4 --timeout 60
3. Add every variable from env_additions.txt in Render's Environment tab.
4. Open https://YOUR-APP.onrender.com/healthz  -> should say "ok".
5. Twilio WhatsApp webhook URL:  https://YOUR-APP.onrender.com/whatsapp
6. Telegram alerts: open your own bot once and press Start, or Telegram refuses to message you.

Render free apps sleep after ~15 minutes idle: the first message after a sleep takes ~30-60 s.
Ping /healthz every 10 minutes with a free uptime monitor if that matters.

## Run the tests
python -m pytest tests/test_upgrade.py -q

## Landing page + café demo (v2)
- index.html : your landing page, now talking to the LIVE bot (typing dots, mic button, robot moods follow the replies).
  Open it and set RENDER_URL near the top of its <script> to your Render address.
- business_profile.cafe.json + faq.cafe.json : the Brew & Bite Café demo data (English only).
  On the Render demo service set:  BUSINESS_PROFILE_PATH=business_profile.cafe.json   FAQ_PATH=faq.cafe.json
  For YOUR other businesses, copy those two files and edit them. Nothing else changes.
- CORS_ORIGINS must contain your GitHub Pages address, e.g. https://YOURNAME.github.io (no path, no trailing slash).
  To test index.html from your laptop add:  http://127.0.0.1:5500,http://localhost:5500,null
