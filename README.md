<p align="center">
  <h1 align="center">KickHarvest</h1>
  <p align="center">VPS-ready fork of <a href="https://github.com/Ab-code520/kick-miner-pro">kick-miner-pro</a> — AFK Kick.com drop &amp; XP farmer with game filtering, campaign queue, daily rewards, and stall protection</p>
</p>

<p align="center">
  <img src="assets/dashboard.png" alt="KickHarvest Web UI" width="800">
</p>

---

## What Changed From Upstream

- 🎯 Inventory queue (Mine This / + Queue), finished campaigns are skipped automatically, Smart Priority fallback.
- 🔁 **Auto-switch on offline / category change** — checks the active streamer every 2 minutes via Kick's channel API and switches automatically if they go offline or change game
- 🔒 **Localhost-bound Docker Compose** — binds `127.0.0.1:3200:3200` by default so your Web UI and cookies aren't exposed publicly

---

## Quick Start (VPS)

### 1. Clone & Start

```bash
git clone https://github.com/DevDocc/KickHarvest.git
cd KickHarvest
mkdir -p data
docker compose up -d --build
```

### 2. Access the Web UI (SSH Tunnel)

From your local PC:

```bash
ssh -L 3200:127.0.0.1:3200 user@your-vps-ip
```

Then open `http://localhost:3200`.

### 3. Add Your Kick Cookies

1. Install **Get cookies.txt LOCALLY** ([Chrome](https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc) / [Firefox](https://addons.mozilla.org/en-US/firefox/addon/get-cookies-txt-locally/)).
2. Log in to [Kick.com](https://kick.com) and export cookies in Netscape `cookies.txt` format.
3. Open **Settings → Kick Cookies** in the Web UI (`http://localhost:3200`) and either upload `cookies.txt` or paste its contents and click **Save Cookies** (stored write-only in `./data/cookies.txt`).
   *(Or copy via `scp cookies.txt user@your-vps-ip:~/KickHarvest/data/cookies.txt` and click **Settings → Reload → Start Mining**.)*

If `/app/data/cookies.txt` exists (e.g. Docker secret), the Kick Cookies section is hidden and `/api/cookies` POST/DELETE return 403.

---

## Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `PORT` | Web UI port | `3200` |
| `KICK_DATA_DIR` | Data directory | `/app/data` |
| `TZ` | Timezone | `UTC` |
| `HTTP_PROXY` | HTTP proxy (optional) | - |
| `HTTPS_PROXY` | HTTPS proxy (optional) | - |

## Project Structure

```
KickHarvest/
├── src/
│   ├── client.py      # Kick API + TLS fingerprint
│   ├── farmer.py      # Scheduling logic
│   ├── state.py       # State management
│   ├── cookies.py     # Cookie parser & validator
│   └── web/app.py     # Flask API
├── webui/
│   ├── templates/     # HTML
│   └── static/        # JS/CSS + i18n/*.json
├── Dockerfile
└── requirements.txt
```

---

## Supported Platforms

| Architecture | Image |
|--------------|-------|
| x86_64 (Intel/AMD) | `ghcr.io/devdocc/kickharvest:latest` |
| ARM64 (M1/M2/RPi) | `ghcr.io/devdocc/kickharvest:latest` |

---

## Changelog

### v1.0.3
- ✨ TLS fingerprint bypass (Chrome 120)
- ✨ Version auto-check
- ✨ Multi-arch Docker build (amd64 + arm64)
- 🔧 Fix progress not updating
- 🔧 Fix status display
- ⚡ Optimize user_event timing (60s)

### v1.0.1
- ✨ Initial release
- ✨ Smart priority scheduling
- ✨ Auto-claim rewards
- ✨ Web control panel
- ✨ Multi-account support

---

## License

[MIT License](LICENSE)
