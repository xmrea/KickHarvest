import threading
import asyncio
import json
import logging
import os
import ssl
import http.client
from datetime import datetime, timezone
from flask import Flask, jsonify, request, render_template, Response

from src.state import state
from src.farmer import farmer, _classify_campaigns
from src import config
from src.cookies import get_token_string, cookies_exist, validate_netscape_cookies

SETTINGS_FILE = str(config.DATA_DIR / "settings.json")

DEFAULT_SETTINGS = {
    "language": "en",
    "dark_mode": True,
    "mining_strategy": "smart_priority",
    "manual_games": [],
    "proxy": "",
    "auto_claim": True,
    "target_games": os.environ.get("TARGET_GAMES", ""),
    "target_campaign_id": "",
    "campaign_queue": [],
}

SUPPORTED_LANGUAGES = (
    ("en", "English"),
    ("es", "Español"),
    ("pt", "Português"),
    ("tr", "Türkçe"),
    ("ar", "العربية"),
    ("zh", "中文"),
)
SUPPORTED_LANG_CODES = {code for code, _ in SUPPORTED_LANGUAGES}

_ssl_ctx = ssl.create_default_context()


# ── Shared helpers (use src.cookies module) ──────────────────────
# Backward-compatible aliases
_cookies_exist = cookies_exist
_read_session_token = get_token_string


def _kick_api(method, path, token, body=None):
    conn = None
    try:
        conn = http.client.HTTPSConnection("web.kick.com", context=_ssl_ctx, timeout=10)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "KickHarvest/1.0",
        }
        if body:
            headers["Content-Type"] = "application/json"
            conn.request(method, path, body=json.dumps(body), headers=headers)
        else:
            conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except Exception:
            data = {"error": "Unexpected response format from upstream API"}
        return resp.status, data
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                s.update(json.load(f))
        except Exception:
            pass
    return s


def _atomic_write_text(path, content, mode=None):
    """Write text atomically via temp file + os.replace."""
    target = str(path)
    parent = os.path.dirname(os.path.abspath(target))
    os.makedirs(parent, exist_ok=True)
    tmp_path = f"{target}.{os.getpid()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(content)
    if mode is not None:
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
    os.replace(tmp_path, target)


def save_settings(settings):
    try:
        _atomic_write_text(SETTINGS_FILE, json.dumps(settings, indent=4, ensure_ascii=False))
    except Exception as e:
        logging.error(f"Failed to save settings: {e}")
        raise


def _clean_games(value):
    """Ordered, unique (case-insensitive), string-only game list."""
    clean, seen = [], set()
    for g in (value if isinstance(value, list) else []):
        if not isinstance(g, str):
            continue
        g = g.strip()[:100]
        if g and g.casefold() not in seen:
            seen.add(g.casefold())
            clean.append(g)
    return clean


def _manual_signature(s):
    """What the farmer cares about for manual mode. The game list only matters in manual mode,
    so editing the inventory filter while in Smart mode must NOT drop the running stream."""
    strategy = s.get("mining_strategy")
    games = tuple(s.get("manual_games") or []) if strategy == "manual" else ()
    return (strategy, games)


# ── Flask App ────────────────────────────────────────────────────

def create_app():
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    app = Flask(__name__,
                template_folder=os.path.join(base_dir, "webui", "templates"),
                static_folder=os.path.join(base_dir, "webui", "static"))
    app.secret_key = os.urandom(24).hex()
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    import time as _time
    asset_version = str(int(_time.time()))

    farmer_loop = asyncio.new_event_loop()

    def _run_farmer_loop():
        asyncio.set_event_loop(farmer_loop)
        farmer_loop.run_forever()

    farmer_thread = threading.Thread(target=_run_farmer_loop, daemon=True)
    farmer_thread.start()

    import atexit
    def _cleanup_loop():
        farmer_loop.call_soon_threadsafe(farmer_loop.stop)
        farmer_thread.join(timeout=5)
        farmer_loop.close()
    atexit.register(_cleanup_loop)

    def run_async(coro):
        return asyncio.run_coroutine_threadsafe(coro, farmer_loop)

    def auto_start():
        import time; time.sleep(2)
        if _cookies_exist() and not farmer.is_running:
            state.log("Auto-starting farmer (cookies detected)...")
            # Double-check is_running inside the event loop to prevent double-start
            run_async(farmer.run())
        elif not _cookies_exist():
            state.log("No cookies found. Farmer idle. Use web UI to configure.")

    threading.Thread(target=auto_start, daemon=True).start()

    # ── Routes ───────────────────────────────────────────────────

    @app.route("/")
    def index():
        running = farmer.is_running
        if running and state.current_streamer:
            action = "farming"
        elif running:
            action = "waiting"
        else:
            action = "idle"
        current_lang = load_settings().get("language", "en")
        if current_lang not in SUPPORTED_LANG_CODES:
            current_lang = "en"
        return render_template("index.html",
            farmer_running=running,
            farmer_action=action,
            authenticated=_cookies_exist(),
            current_streamer=state.current_streamer or "",
            asset_v=asset_version,
            languages=SUPPORTED_LANGUAGES,
            current_lang=current_lang,
        )

    @app.route("/api/health")
    def api_health():
        return jsonify({"status": "ok"})

    @app.route('/api/version')
    def version():
        return jsonify({
            "current_version": "KickHarvest",
            "latest_version": None,
            "update_available": False,
            "download_url": "https://github.com/DevDocc/KickHarvest",
        })


    @app.route("/api/status")
    def api_status():
        if farmer.is_running and state.current_streamer:
            action = "Farming"
            status = "RUNNING"
        elif farmer.is_running:
            action = "Waiting"
            status = "RUNNING"
        else:
            action = "Idle"
            status = "STOPPED"
        queue = config.get_campaign_queue()
        current = load_settings()
        return jsonify({
            "authenticated": _cookies_exist(),
            "target_games": config.get_target_games(),
            "target_campaign_id": queue[0] if queue else "",
            "campaign_queue": queue,
            "mining_strategy": current.get("mining_strategy", "smart_priority"),
            "manual_games": _clean_games(current.get("manual_games")),
            "streamers": state.get_priorities(),
            "farmer": {
                "status": status,
                "logs": state.get_logs(50),
                "current_streamer": state.current_streamer,
                "current_action": action,
                "network_error": state.network_error,
                "campaign": state.current_campaign,
            },
            "priorities": state.get_priorities(),
        })

    @app.route("/api/profile")
    def api_profile():
        token = _read_session_token()
        if not token:
            return jsonify({"error": "No session_token found"}), 401

        auth_headers = {"Authorization": f"Bearer {token}"}

        def _fetch_kick(path, host="web.kick.com"):
            try:
                data = farmer.client._request(f"https://{host}{path}", extra_headers=auth_headers)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
            if host == "web.kick.com":
                try:
                    st, data = _kick_api("GET", path, token)
                    if st == 200 and isinstance(data, dict):
                        return data
                except Exception:
                    pass
            return {}

        lvl_raw = _fetch_kick("/api/v1/gamification/user/level")
        lvl = lvl_raw.get("data") if isinstance(lvl_raw.get("data"), dict) else lvl_raw
        if not isinstance(lvl, dict) or lvl.get("level") is None:
            return jsonify({"error": "Failed to fetch Kick level"}), 502

        badge = lvl.get("badge") if isinstance(lvl.get("badge"), dict) else {}
        badge_url = badge.get("animated_image_url") or badge.get("image_url") or ""

        username = None
        for host, path in (
            ("kick.com", "/api/v1/user"),
            ("web.kick.com", "/api/v1/user"),
            ("web.kick.com", "/api/v1/user/session"),
            ("kick.com", "/api/v1/user/session"),
        ):
            sess_raw = _fetch_kick(path, host=host)
            sess = sess_raw.get("data") if isinstance(sess_raw.get("data"), dict) else sess_raw
            if isinstance(sess, dict):
                user_obj = sess.get("user") if isinstance(sess.get("user"), dict) else sess
                username = user_obj.get("username") or user_obj.get("slug")
                if username:
                    break

        streak_val = None
        streak_raw = _fetch_kick("/api/v1/gamification/streak?window_size=7")
        s_data = streak_raw.get("data") if isinstance(streak_raw.get("data"), dict) else streak_raw
        if isinstance(s_data, dict):
            for key in ("length_days", "current_streak", "streak", "streak_count", "count"):
                if isinstance(s_data.get(key), (int, float)):
                    streak_val = int(s_data[key])
                    break

        challenges = []
        ch_raw = _fetch_kick("/api/v1/gamification/challenges")
        ch_list = ch_raw.get("data") if isinstance(ch_raw.get("data"), list) else []
        for ch in ch_list:
            if not isinstance(ch, dict):
                continue
            cond = ch.get("condition") if isinstance(ch.get("condition"), dict) else {}
            winner = ch.get("winner") if isinstance(ch.get("winner"), dict) else {}
            challenges.append({
                "id": ch.get("id", ""),
                "name": ch.get("name", ""),
                "status": ch.get("status", ""),
                "progress": cond.get("progress", 0),
                "threshold": cond.get("threshold", 0),
                "thumbnail_url": winner.get("thumbnail_url") or "",
                "rarity": winner.get("rarity") or "",
            })

        return jsonify({
            "username": username,
            "level": lvl.get("level"),
            "progress_xp": lvl.get("progress_xp", 0),
            "xp_to_next_level": lvl.get("xp_to_next_level", 0),
            "total_xp": lvl.get("total_xp", 0),
            "badge_url": badge_url,
            "static_badge_url": badge.get("image_url") or "",
            "streak": streak_val,
            "challenges": challenges,
        })

    @app.route("/api/claim_challenge", methods=["POST"])
    def api_claim_challenge():
        token = _read_session_token()
        if not token:
            return jsonify({"error": "No session_token found"}), 401
        data = request.get_json(force=True)
        cid = str(data.get("challenge_id") or "").strip()
        if not cid:
            return jsonify({"error": "challenge_id required"}), 400
        try:
            status, resp = _kick_api("POST", f"/api/v1/gamification/challenges/{cid}/claim", token, {})
        except Exception as e:
            return jsonify({"error": str(e)}), 502
        if 200 <= status < 300:
            return jsonify({"ok": True, "response": resp})
        return jsonify({"error": "claim failed", "status": status, "response": resp}), status

    @app.route("/api/select", methods=["POST"])
    def api_select():
        data = request.get_json(force=True)
        if not _cookies_exist():
            return jsonify({"ok": False, "msg": "Cookies missing"}), 400
        run_async(farmer.run())
        return jsonify({"ok": True})

    @app.route("/api/start", methods=["POST"])
    def api_start():
        if farmer.is_running:
            return jsonify({"error": "already running"}), 400
        run_async(farmer.run())
        # Wait briefly to check if farmer started successfully
        import time; time.sleep(0.5)
        if farmer.is_running:
            return jsonify({"ok": True})
        return jsonify({"error": "Farmer failed to start"}), 500

    @app.route("/api/stop_farmer", methods=["POST"])
    def api_stop_farmer():
        state.request_stop()
        return jsonify({"ok": True})

    @app.route("/api/save_cookies", methods=["POST"])
    def api_save_cookies():
        data = request.get_json(force=True)
        content = data.get("content", "{}")
        try:
            parsed = json.loads(content)
            if not parsed.get("session_token"):
                return jsonify({"error": "Missing session_token in cookies"}), 400
            config.COOKIES_FILE.write_text(content)
            if not farmer.is_running:
                run_async(farmer.run())
            return jsonify({"ok": True})
        except json.JSONDecodeError:
            return jsonify({"error": "Invalid JSON"}), 400
        except Exception:
            return jsonify({"error": "Failed to save cookies"}), 400

    @app.route("/api/set_priority", methods=["POST"])
    def api_set_priority():
        import re
        data = request.get_json(force=True)
        username = data.get("username", "").strip()
        if username:
            # Validate username format (alphanumeric, underscores, hyphens, max 50 chars)
            if not re.match(r'^[a-zA-Z0-9_-]{1,50}$', username):
                return jsonify({"error": "Invalid username format"}), 400
            if data.get("enable", True):
                state.add_priority(username)
            else:
                state.remove_priority(username)
        return jsonify({"ok": True})

    @app.route("/api/logs")
    def api_logs():
        return jsonify({"logs": state.get_logs(100)})

    @app.route("/api/campaigns")
    def api_campaigns():
        token = _read_session_token()
        if not token:
            return jsonify({"error": "No session_token found"}), 401

        try:
            c_status, c_data = _kick_api("GET", "/api/v1/drops/campaigns", token)
            p_status, p_data = _kick_api("GET", "/api/v1/drops/progress", token)
        except Exception as e:
            return jsonify({"error": str(e)}), 502

        if c_status != 200:
            return jsonify({"error": "campaigns fetch failed", "status": c_status}), c_status
        if p_status != 200:
            return jsonify({"error": "progress fetch failed", "status": p_status}), p_status

        # Progress map
        progress_map = {}
        for p in (p_data if isinstance(p_data, list) else p_data.get("data", p_data.get("campaigns", []))):
            cid = p.get("campaign_id") or p.get("id")
            if cid:
                progress_map[cid] = p

        # Merge campaigns
        merged = []
        campaigns_raw = c_data if isinstance(c_data, list) else c_data.get("data", c_data.get("campaigns", []))
        for camp in campaigns_raw:
            cid = camp.get("id")
            prog = progress_map.get(cid, {})
            rewards = []
            for r in camp.get("rewards", []):
                rid = r.get("id")
                claimed = False
                r_progress = 0
                for rp in prog.get("rewards", []):
                    if rp.get("reward_id") == rid or rp.get("id") == rid:
                        claimed = rp.get("claimed", False)
                        r_progress = rp.get("progress", 0)
                        break
                rewards.append({
                    "id": rid, "name": r.get("name", ""),
                    "image_url": r.get("image_url", r.get("image", "")),
                    "required_units": r.get("required_units", r.get("amount", 0)),
                    "claimed": claimed, "progress": r_progress,
                })

            cat = camp.get("category", {})
            org = camp.get("organization", {})
            channels = [ch.get("slug", "") for ch in camp.get("channels", []) if ch.get("slug")]
            claimed_count = sum(1 for r in rewards if r["claimed"])

            merged.append({
                "id": cid, "name": camp.get("name", ""), "status": camp.get("status", ""),
                "category": {"image_url": cat.get("image_url", cat.get("image", "")), "name": cat.get("name", "")},
                "organization": {"name": org.get("name", ""), "logo_url": org.get("logo_url", org.get("logo", ""))},
                "rewards": rewards,
                "total_drops": len(rewards),
                "claimed_drops": claimed_count,
                "progress_units": prog.get("progress_units", prog.get("progress", 0)),
                "starts_at": camp.get("starts_at", ""), "ends_at": camp.get("ends_at", ""),
                "url": camp.get("url", ""),
                "rule": camp.get("rule", camp.get("rules", "")),
                "channels": channels,
                "priority": "specific" if channels else "general",
            })

        merged.sort(key=lambda x: (0 if x["priority"] == "specific" else 1,
                                    sum(1 for r in x["rewards"] if not r["claimed"])))
        return jsonify({"campaigns": merged, "fetched_at": datetime.now(timezone.utc).isoformat()})

    @app.route("/api/claim", methods=["POST"])
    def api_claim():
        token = _read_session_token()
        if not token:
            return jsonify({"error": "No session_token found"}), 401
        data = request.get_json(force=True)
        campaign_id = data.get("campaign_id")
        reward_id = data.get("reward_id")
        if not campaign_id or not reward_id:
            return jsonify({"error": "campaign_id and reward_id required"}), 400
        try:
            status, resp = _kick_api("POST", "/api/v1/drops/claim", token, {"campaign_id": campaign_id, "reward_id": reward_id})
        except Exception as e:
            return jsonify({"error": str(e)}), 502
        if status == 200:
            return jsonify({"ok": True, "response": resp})
        return jsonify({"error": "claim failed", "status": status, "response": resp}), status

    @app.route("/api/image_proxy")
    def api_image_proxy():
        MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10MB limit

        url = request.args.get("url", "")
        if not url or not url.startswith("https://"):
            return "", 400

        from urllib.parse import urlparse
        parsed = urlparse(url)

        # Validate URL structure
        if parsed.username or parsed.password:
            return "", 403  # Block URLs with user info
        if parsed.port and parsed.port != 443:
            return "", 403  # Only allow standard HTTPS port

        host = parsed.hostname
        if host not in ("files.kick.com", "ext.kick.com", "ext.cdn.kick.com", "content.kick.com", "images.kick.com", "static.kick.com"):
            return "", 403

        # Build path with query parameters
        path = parsed.path
        if parsed.query:
            path = f"{path}?{parsed.query}"

        conn = None
        try:
            conn = http.client.HTTPSConnection(host, context=_ssl_ctx, timeout=10)
            conn.request("GET", path, headers={
                "User-Agent": "Mozilla/5.0", "Referer": "https://kick.com/", "Accept": "image/*,*/*",
            })
            resp = conn.getresponse()
            if resp.status != 200:
                return "", resp.status

            # Read with size limit
            content_length = resp.getheader("Content-Length")
            if content_length and int(content_length) > MAX_IMAGE_SIZE:
                return "", 413  # Payload Too Large

            data = resp.read(MAX_IMAGE_SIZE + 1)
            if len(data) > MAX_IMAGE_SIZE:
                return "", 413

            return Response(data, content_type=resp.getheader("content-type", "image/png"),
                            headers={"Cache-Control": "public, max-age=86400"})
        except Exception:
            return "", 502
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    @app.route("/api/mine_campaign", methods=["POST"])
    def api_mine_campaign():
        data = request.get_json(force=True)
        cid = str(data.get("campaign_id") or "").strip()
        current = load_settings()
        queue = config.get_campaign_queue()
        if cid:
            queue = [cid] + [q for q in queue if q != cid]
        else:
            queue = []
        current["campaign_queue"] = queue
        current["target_campaign_id"] = queue[0] if queue else ""
        try:
            save_settings(current)
        except Exception as e:
            return jsonify({"error": f"Failed to save settings: {e}"}), 500

        if farmer.is_running:
            state.request_switch()
        elif _cookies_exist():
            run_async(farmer.run())
        return jsonify({"ok": True, "target_campaign_id": current["target_campaign_id"], "campaign_queue": queue})

    @app.route("/api/queue", methods=["POST"])
    def api_queue():
        data = request.get_json(force=True)
        action = str(data.get("action") or "").strip().lower()
        cid = str(data.get("campaign_id") or "").strip()
        direction = str(data.get("direction") or "").strip().lower()

        current = load_settings()
        queue = config.get_campaign_queue()
        old_head = queue[0] if queue else ""

        if action == "add" and cid:
            if cid not in queue:
                queue.append(cid)
        elif action == "remove" and cid:
            queue = [q for q in queue if q != cid]
        elif action == "move" and cid in queue:
            idx = queue.index(cid)
            if direction == "up" and idx > 0:
                queue[idx - 1], queue[idx] = queue[idx], queue[idx - 1]
            elif direction == "down" and idx < len(queue) - 1:
                queue[idx + 1], queue[idx] = queue[idx], queue[idx + 1]
        elif action == "clear":
            queue = []
        else:
            return jsonify({"error": "Invalid queue action"}), 400

        new_head = queue[0] if queue else ""
        current["campaign_queue"] = queue
        current["target_campaign_id"] = new_head
        try:
            save_settings(current)
        except Exception as e:
            return jsonify({"error": f"Failed to save queue: {e}"}), 500

        if new_head != old_head:
            if farmer.is_running:
                state.request_switch()
            elif new_head and _cookies_exist():
                run_async(farmer.run())
        return jsonify({"ok": True, "campaign_queue": queue, "target_campaign_id": new_head})

    @app.route("/api/settings")
    def api_settings():
        return jsonify(load_settings())

    @app.route("/api/settings", methods=["POST"])
    def api_save_settings_route():
        data = request.get_json(force=True)
        if not isinstance(data, dict):
            return jsonify({"error": "Invalid payload"}), 400
        current = load_settings()
        prev_games = current.get("target_games", "")
        prev_cid = current.get("target_campaign_id", "")
        prev_queue = list(current.get("campaign_queue") or [])
        prev_proxy = current.get("proxy", "")
        prev_manual_sig = _manual_signature(current)
        for key in DEFAULT_SETTINGS:
            if key in data:
                current[key] = data[key]
        if "campaign_queue" in data and "target_campaign_id" not in data:
            q = [str(x).strip() for x in (current.get("campaign_queue") or []) if str(x).strip()]
            current["campaign_queue"] = q
            current["target_campaign_id"] = q[0] if q else ""

        # Validate strategy and manual game list (ordered, unique, strings only)
        if current.get("mining_strategy") not in ("smart_priority", "manual"):
            current["mining_strategy"] = "smart_priority"
        current["manual_games"] = _clean_games(current.get("manual_games"))

        try:
            save_settings(current)
        except Exception as e:
            return jsonify({"error": f"Failed to save settings: {e}"}), 500
        farmer._settings_cache = None
        if current.get("proxy", "") != prev_proxy:
            farmer.client.set_proxy(current.get("proxy") or None)
        if farmer.is_running and (
            current.get("target_games", "") != prev_games
            or current.get("target_campaign_id", "") != prev_cid
            or list(current.get("campaign_queue") or []) != prev_queue
            or _manual_signature(current) != prev_manual_sig
        ):
            state.request_switch()
        return jsonify({"ok": True, "settings": current})

    @app.route("/api/test_proxy", methods=["POST"])
    def api_test_proxy():
        """Test proxy connection by making a request to Kick API."""
        import urllib.request
        import urllib.error
        import socket
        import ipaddress
        from urllib.parse import urlparse

        data = request.get_json(force=True)
        proxy_url = data.get("proxy", "").strip()

        if not proxy_url:
            return jsonify({"ok": False, "error_code": "unknown", "detail": "Empty proxy URL"})

        # Validate proxy URL format
        try:
            parsed = urlparse(proxy_url)
            if parsed.scheme not in ('http', 'https'):
                return jsonify({"ok": False, "error_code": "unknown", "detail": "Only http:// or https:// is supported"})
            if not parsed.hostname:
                return jsonify({"ok": False, "error_code": "unknown", "detail": "Invalid proxy URL format"})

            # Block internal/private IPs to prevent SSRF
            try:
                ip = ipaddress.ip_address(parsed.hostname)
                if ip.is_private or ip.is_loopback or ip.is_link_local:
                    return jsonify({"ok": False, "error_code": "unknown", "detail": "Private/loopback proxy addresses are not allowed"})
            except ValueError:
                # Not an IP address, check for localhost
                if parsed.hostname in ('localhost', '127.0.0.1', '::1'):
                    return jsonify({"ok": False, "error_code": "unknown", "detail": "Localhost proxy addresses are not allowed"})
        except Exception:
            return jsonify({"ok": False, "error_code": "unknown", "detail": "Invalid proxy URL"})

        try:
            # Create a proxy handler
            proxy_handler = urllib.request.ProxyHandler({
                'http': proxy_url,
                'https': proxy_url,
            })
            opener = urllib.request.build_opener(proxy_handler)

            # Test request to a lightweight endpoint
            test_url = "https://httpbin.org/ip"
            req = urllib.request.Request(test_url, headers={
                'User-Agent': 'KickHarvest/1.0',
            })

            # Set timeout to 10 seconds
            response = opener.open(req, timeout=10)
            result = json.loads(response.read().decode())

            return jsonify({
                "ok": True,
                "ip": result.get("origin", "unknown"),
            })

        except urllib.error.URLError as e:
            return jsonify({"ok": False, "error_code": "connection", "detail": str(e.reason)})
        except socket.timeout:
            return jsonify({"ok": False, "error_code": "timeout"})
        except Exception as e:
            return jsonify({"ok": False, "error_code": "unknown", "detail": str(e)})

    @app.route("/api/lang")
    def api_lang():
        lang = load_settings().get("language", "en")
        return jsonify({"lang": lang if lang in SUPPORTED_LANG_CODES else "en"})

    @app.route("/api/set_lang/<lang>", methods=["POST"])
    def api_set_lang(lang):
        if lang not in SUPPORTED_LANG_CODES:
            return jsonify({"error": "unsupported language"}), 400
        current = load_settings()
        current["language"] = lang
        try:
            save_settings(current)
        except Exception as e:
            return jsonify({"error": f"Failed to save language: {e}"}), 500
        return jsonify({"ok": True, "lang": lang})

    @app.route("/api/cookies", methods=["POST", "DELETE"])
    def api_upload_cookies():
        if request.method == "DELETE":
            if farmer.is_running:
                state.request_stop()
            for p in (config.DATA_DIR / "cookies.txt", config.COOKIES_FILE):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            return jsonify({"ok": True})

        MAX_BYTES = 512 * 1024
        if "file" in request.files:
            raw = request.files["file"].read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                return jsonify({"ok": False, "error_code": "too_large"}), 400
            content = raw.decode("utf-8", errors="replace")
        else:
            data = request.get_json(silent=True) or {}
            content = data.get("content", "")
            if len(content.encode("utf-8")) > MAX_BYTES:
                return jsonify({"ok": False, "error_code": "too_large"}), 400

        ok, error_code = validate_netscape_cookies(content)
        if not ok:
            return jsonify({"ok": False, "error_code": error_code}), 400

        txt_path = config.DATA_DIR / "cookies.txt"
        _atomic_write_text(txt_path, content.strip() + "\n", mode=0o600)
        if farmer.is_running:
            state.request_stop()
            import time as _t
            for _ in range(20):
                if not farmer.is_running:
                    break
                _t.sleep(0.1)
        if not farmer.is_running:
            run_async(farmer.run())
        return jsonify({"ok": True})

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
