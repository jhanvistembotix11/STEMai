# Deploying STEMbotix AI on a VPS (no Docker)

Two systemd services, one nginx vhost:

```
nginx :443  learn.blockzieai.com
  └→ stemai-frontend.service   gunicorn 127.0.0.1:3000   (pages + /api proxy)
       └→ stemai-backend.service uvicorn 127.0.0.1:8123  (FastAPI + OpenRouter)
```

Python 3.10+ required. Each service has its own venv inside its folder.

Real environment variables take precedence over `.env`, so a unit file's
`Environment=` or `FRONTEND_PORT=3001 python app.py` overrides the file — which
is what the staged cutover below relies on.

## 1. Clone and configure

```bash
git clone https://github.com/STEMbotix11/STEMai.git
cd STEMai
cp .env.example .env && nano .env
chmod 600 .env
```

Must-set:
- `OPENROUTER_API_KEYS` — comma-separated pool; without at least one, every AI
  request fails. Requests pick a key at random to spread free-tier quota.
- Models: leave `CHAT_MODEL` empty. They are routed live from OpenRouter's
  catalogue by measured latency — see `/api/health` for the current pool.
- `AUTH_SECRET` — `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
  The backend refuses to start with `APP_ENV=production` and no secret. Rotating
  it logs everyone out.
- `APP_DB` — point at `<repo>/data/teacher.db` so it survives deploys.

## 2. Install dependencies

```bash
python3 -m venv STEMai-backend/venv
STEMai-backend/venv/bin/pip install -r STEMai-backend/requirements.txt
python3 -m venv STEMai-frontend/venv
STEMai-frontend/venv/bin/pip install -r STEMai-frontend/requirements.txt
```

`requirements.txt` already includes playwright, pyvirtualdisplay and
faster-whisper. They are imported lazily, so chat works even if they fail to
install, but each needs system packages before its feature works:

```bash
sudo apt install -y xvfb x11-utils ffmpeg          # Blockzie control + STT
STEMai-backend/venv/bin/playwright install chromium
sudo apt install -y g++ nodejs bubblewrap          # Programming Lab C/C++/JS + sandbox
# arduino-cli for firmware compile (see its own install docs)
```

Budget ~1.5 GB of disk for the backend venv. On a small box set
`WHISPER_MODEL=base` in `.env`, or comment the three extras out of
`requirements.txt` — the app degrades gracefully.

`deploy.sh` pre-warms the Whisper weights so the first voice message does not
download 500 MB inside a request (and time out). Set `PRELOAD_STT=0` to skip.

## 3. Services

Edit `User` and the paths in both unit files, then:

```bash
sudo cp deploy/stemai-backend.service deploy/stemai-frontend.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now stemai-backend stemai-frontend
journalctl -u stemai-backend -f
```

## 4. nginx + TLS

```bash
sudo cp deploy/nginx-stemai.conf /etc/nginx/sites-available/learn.blockzieai.com
sudo ln -s /etc/nginx/sites-available/learn.blockzieai.com /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d learn.blockzieai.com
```

## 5. Updating

```bash
chmod +x deploy/deploy.sh   # first time only, if git did not preserve the bit
deploy/deploy.sh
```
Pulls, reinstalls deps, restarts both services, then health-checks them and runs
a real OpenRouter call. Rollback is `git reset --hard <old-sha> && deploy/deploy.sh`.

## Cutting over from the old Docker setup without downtime

The containers keep serving while you stage the new setup on spare ports:

```bash
# 1. Stage: run the new services on 8124/3001 (leave Docker on 8123/3000).
#    In .env temporarily: BACKEND_PORT=8124, BACKEND_URL=http://127.0.0.1:8124
#    and --bind 127.0.0.1:3001 in the frontend unit.
sudo systemctl start stemai-backend stemai-frontend

# 2. Verify the staged stack directly, bypassing nginx:
curl -s http://127.0.0.1:8124/health
curl -s http://127.0.0.1:8124/api/llm-selftest      # the real OpenRouter status
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3001/

# 3. Flip: point `proxy_pass` in the nginx vhost at 3001, `sudo nginx -t`,
#    `sudo systemctl reload nginx`. Rollback = point it back at 3000 and reload.

# 4. Once happy: docker compose down, restore the standard ports
#    (8123/3000) in .env and the unit, and restart both services.
```

## Diagnosing AI failures

`GET /api/llm-selftest` makes one real call and reports the upstream status:

```bash
curl -s http://127.0.0.1:8123/api/llm-selftest
```
- `openrouter_status: 401` → the key is wrong or revoked.
- `402` → the account is out of credits; add credits or put a `:free` model in
  `CHAT_FALLBACK_MODELS`.
- `404` → `CHAT_MODEL` is not a real slug.
- `429` → rate limited; the model is put on a 5-minute cooldown automatically.

`GET /health` shows which models are configured and whether the key loaded.

## Logs

`journalctl -u stemai-backend -f` and `journalctl -u stemai-frontend -f`.
Set `LOG_LEVEL=DEBUG` in `.env` for per-request detail.
