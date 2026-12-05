import threading
import asyncio
import json
import logging
import os
import re
import ssl
import http.client
from datetime import datetime, timezone
from flask import Flask, jsonify, request, render_template, Response

from src.state import state
from src.farmer import farmer, _claim_needs_account
from src import config
from src.cookies import (
    get_token_string,
    cookies_exist,
    validate_netscape_cookies,
    secret_cookies_present,
    load_cookie_header,
)

SETTINGS_FILE = str(config.DATA_DIR / "settings.json")

DEFAULT_SETTINGS = {
    "language": "en",
    "dark_mode": True,
    "proxy": "",
    "auto_claim": True,
    "followed_only": False,
    "campaign_queue": [],
    "excluded_campaigns": [],
    "followed_priority": [],
}

SUPPORTED_LANGUAGES = (
    ("en", "English"),
    ("tr", "Türkçe"),
    ("zh", "中文"),
)
SUPPORTED_LANG_CODES = {code for code, _ in SUPPORTED_LANGUAGES}

_ssl_ctx = ssl.create_default_context()

# Bounded failed-image cache (prevents repeated slow Kick lookups for broken badge URLs)
_failed_img_lock = threading.Lock()
_failed_img_urls = set()
_MAX_FAILED_IMG_URLS = 300

# Followed channels cache & background refresh state
_followed_refresh_lock = threading.Lock()
_followed_refresh_state = {"running": False, "fetched": 0, "error": None}
_followed_live_lock = threading.Lock()
_followed_live_cache = {"channels": [], "fetched_at": 0.0}
_FOLLOWED_LIVE_TTL = 90.0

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
    s.update(config.load_runtime_settings())
    return s


def _atomic_write_text(path, content, mode=None):
    """Write text atomically via temp file + os.replace."""
    target = str(path)
    parent = os.path.dirname(os.path.abspath(target))
    os.makedirs(parent, exist_ok=True)
    tmp_path = f"{target}.{os.getpid()}.{threading.get_ident()}.tmp"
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
        config.save_runtime_settings_fields(settings)
    except Exception as e:
        logging.error(f"Failed to save settings: {e}")
        raise


def _read_followed_cache():
    try:
        if config.FOLLOWED_CHANNELS_FILE.exists():
            data = json.loads(config.FOLLOWED_CHANNELS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("channels"), list):
                return data
    except Exception as e:
        logging.warning(f"Failed to read followed_channels.json: {e}")
    return {"channels": [], "updated_at": None}


def _sort_followed_with_priority(channels, priority):
    rank = {slug.lower(): idx for idx, slug in enumerate(priority or [])}
    return sorted(
        channels,
        key=lambda ch: (
            0 if str(ch.get("slug", "")).lower() in rank else 1,
            rank.get(str(ch.get("slug", "")).lower(), 999999),
        ),
    )


def _start_followed_refresh():
    """Fetch all followed channels once in a background thread (2s delay per page)."""
    if not _cookies_exist():
        return False
    with _followed_refresh_lock:
        if _followed_refresh_state["running"]:
            return True
        _followed_refresh_state["running"] = True
        _followed_refresh_state["fetched"] = 0
        _followed_refresh_state["error"] = None

    def _worker():
        try:
            token = _read_session_token()
            cookie_hdr = load_cookie_header()
            if cookie_hdr and not farmer.client.cookie_header:
                farmer.client.cookie_header = cookie_hdr

            def _on_progress(count):
                with _followed_refresh_lock:
                    _followed_refresh_state["fetched"] = count

            channels = farmer.client.get_followed_channels(
                session_token=token,
                live_only=False,
                max_pages=200,
                page_delay=2.0,
                progress_cb=_on_progress,
            )
            if channels is None:
                with _followed_refresh_lock:
                    _followed_refresh_state["error"] = "fetch_failed"
                return

            payload = {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "channels": channels,
            }
            _atomic_write_text(
                config.FOLLOWED_CHANNELS_FILE,
                json.dumps(payload, indent=2, ensure_ascii=False),
            )
            with _followed_live_lock:
                _followed_live_cache["channels"] = [ch for ch in channels if ch.get("is_live")]
                _followed_live_cache["fetched_at"] = datetime.now(timezone.utc).timestamp()
        except Exception as e:
            logging.warning(f"Followed channels background refresh failed: {e}")
            with _followed_refresh_lock:
                _followed_refresh_state["error"] = str(e)
        finally:
            with _followed_refresh_lock:
                _followed_refresh_state["running"] = False

    threading.Thread(target=_worker, daemon=True, name="followed_refresh").start()
    return True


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
        import time
        time.sleep(2)
        if _cookies_exist():
            if not config.FOLLOWED_CHANNELS_FILE.exists():
                _start_followed_refresh()
            if not farmer.is_running:
                state.log("Auto-starting farmer (cookies detected)...")
                run_async(farmer.run())
        else:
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
            cookies_locked=secret_cookies_present(),
            current_streamer=state.current_streamer or "",
            asset_v=asset_version,
            languages=SUPPORTED_LANGUAGES,
            current_lang=current_lang,
        )

    @app.route("/api/health")
    def api_health():
        return jsonify({"status": "ok"})

    @app.route("/api/version")
    def version():
        return jsonify({
            "current_version": "KickHarvest | xmrea fork - v1.3.0",
            "latest_version": None,
            "update_available": False,
            "download_url": "https://github.com/xmrea/KickHarvest",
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
        return jsonify({
            "authenticated": _cookies_exist(),
            "followed_only": config.get_followed_only(),
            "campaign_queue": config.get_campaign_queue(),
            "excluded_campaigns": config.get_excluded_campaigns(),
            "followed_priority": config.get_followed_priority(),
            "watch_override": farmer.watch_override_username,
            "watch_mode": farmer.watch_mode,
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
        if not _cookies_exist():
            return jsonify({"ok": False, "msg": "Cookies missing"}), 400
        run_async(farmer.run())
        return jsonify({"ok": True})

    @app.route("/api/start", methods=["POST"])
    def api_start():
        if farmer.is_running:
            return jsonify({"error": "already running"}), 400
        run_async(farmer.run())
        import time
        time.sleep(0.5)
        if farmer.is_running:
            return jsonify({"ok": True})
        return jsonify({"error": "Farmer failed to start"}), 500

    @app.route("/api/stop_farmer", methods=["POST"])
    def api_stop_farmer():
        state.request_stop()
        return jsonify({"ok": True})

    @app.route("/api/save_cookies", methods=["POST"])
    def api_save_cookies():
        if secret_cookies_present():
            return jsonify({"ok": False, "error_code": "locked"}), 403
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
        data = request.get_json(force=True)
        username = data.get("username", "").strip()
        if username:
            if not re.match(r"^[a-zA-Z0-9_-]{1,50}$", username):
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

        progress_map = {}
        for p in (p_data if isinstance(p_data, list) else p_data.get("data", p_data.get("campaigns", []))):
            cid = p.get("campaign_id") or p.get("id")
            if cid:
                progress_map[cid] = p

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

        provider = _claim_needs_account(resp)
        if provider:
            farmer.block_claim(reward_id, campaign_id, provider)
            return jsonify({
                "error": "account not linked",
                "needs_account": provider,
                "status": status,
                "response": resp,
            }), (status if status >= 400 else 409)
        if 200 <= status < 300:
            farmer.unblock_claim(reward_id)
            return jsonify({"ok": True, "response": resp})
        return jsonify({"error": "claim failed", "status": status, "response": resp}), status

    @app.route("/api/image_proxy")
    def api_image_proxy():
        MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10MB limit

        url = request.args.get("url", "")
        if not url or not url.startswith("https://"):
            return "", 400

        with _failed_img_lock:
            if url in _failed_img_urls:
                return "", 404

        from urllib.parse import urlparse
        parsed = urlparse(url)

        if parsed.username or parsed.password:
            return "", 403
        if parsed.port and parsed.port != 443:
            return "", 403

        host = parsed.hostname
        if host not in ("files.kick.com", "ext.kick.com", "ext.cdn.kick.com", "content.kick.com", "images.kick.com", "static.kick.com"):
            return "", 403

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
                if resp.status in (400, 403, 404, 410):
                    with _failed_img_lock:
                        if len(_failed_img_urls) >= _MAX_FAILED_IMG_URLS:
                            _failed_img_urls.clear()
                        _failed_img_urls.add(url)
                return "", resp.status

            content_length = resp.getheader("Content-Length")
            if content_length and int(content_length) > MAX_IMAGE_SIZE:
                return "", 413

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
        followed_only = config.get_followed_only()
        if cid and not followed_only:
            farmer.clear_watch_override()

        result = {}

        def _mutate(s):
            queue = config._clean_id_list(s.get("campaign_queue"))
            excluded = config._clean_id_list(s.get("excluded_campaigns"))
            if cid:
                queue = [cid] + [q for q in queue if q != cid]
                excluded = [x for x in excluded if x != cid]
            else:
                queue = []
            s["campaign_queue"] = queue
            s["excluded_campaigns"] = excluded
            result["queue"] = queue
            result["excluded"] = excluded

        try:
            config.update_runtime_settings(_mutate)
        except Exception as e:
            return jsonify({"error": f"Failed to save settings: {e}"}), 500
        farmer._settings_cache = None

        if not followed_only:
            if farmer.is_running:
                state.request_switch()
            elif _cookies_exist():
                run_async(farmer.run())
        return jsonify({"ok": True, "campaign_queue": result["queue"], "excluded_campaigns": result["excluded"]})

    @app.route("/api/queue", methods=["POST"])
    def api_queue():
        data = request.get_json(force=True)
        action = str(data.get("action") or "").strip().lower()
        cid = str(data.get("campaign_id") or "").strip()
        direction = str(data.get("direction") or "").strip().lower()
        if action not in ("add", "remove", "move", "clear") or (action in ("add", "remove", "move") and not cid):
            return jsonify({"error": "Invalid queue action"}), 400

        result = {}

        def _mutate(s):
            queue = config._clean_id_list(s.get("campaign_queue"))
            excluded = config._clean_id_list(s.get("excluded_campaigns"))
            old_head = queue[0] if queue else ""

            if action == "add":
                if cid not in queue:
                    queue.append(cid)
                excluded = [x for x in excluded if x != cid]
            elif action == "remove":
                queue = [q for q in queue if q != cid]
            elif action == "move" and cid in queue:
                idx = queue.index(cid)
                if direction == "up" and idx > 0:
                    queue[idx - 1], queue[idx] = queue[idx], queue[idx - 1]
                elif direction == "down" and idx < len(queue) - 1:
                    queue[idx + 1], queue[idx] = queue[idx], queue[idx + 1]
            elif action == "clear":
                queue = []

            s["campaign_queue"] = queue
            s["excluded_campaigns"] = excluded
            result["queue"] = queue
            result["excluded"] = excluded
            result["old_head"] = old_head
            result["new_head"] = queue[0] if queue else ""

        try:
            config.update_runtime_settings(_mutate)
        except Exception as e:
            return jsonify({"error": f"Failed to save queue: {e}"}), 500
        farmer._settings_cache = None

        if result["new_head"] != result["old_head"] and not config.get_followed_only():
            if result["new_head"]:
                farmer.clear_watch_override()
            if farmer.is_running:
                state.request_switch()
            elif result["new_head"] and _cookies_exist():
                run_async(farmer.run())
        return jsonify({"ok": True, "campaign_queue": result["queue"], "excluded_campaigns": result["excluded"]})

    @app.route("/api/exclude_campaign", methods=["POST"])
    def api_exclude_campaign():
        data = request.get_json(force=True)
        cid = str(data.get("campaign_id") or "").strip()
        if not cid:
            return jsonify({"error": "campaign_id required"}), 400
        exclude = bool(data.get("exclude", True))

        result = {}

        def _mutate(s):
            excluded = config._clean_id_list(s.get("excluded_campaigns"))
            queue = config._clean_id_list(s.get("campaign_queue"))
            if exclude:
                if cid not in excluded:
                    excluded.append(cid)
                queue = [q for q in queue if q != cid]
            else:
                excluded = [x for x in excluded if x != cid]
            s["excluded_campaigns"] = excluded
            s["campaign_queue"] = queue
            result["excluded"] = excluded
            result["queue"] = queue

        try:
            config.update_runtime_settings(_mutate)
        except Exception as e:
            return jsonify({"error": f"Failed to save excluded campaigns: {e}"}), 500
        farmer._settings_cache = None

        if exclude and farmer.is_running:
            if str(farmer._active_campaign_id or "") == cid or (
                farmer._active_campaign_id is None and farmer.watch_mode not in ("followed_fallback", "watch_override")
            ):
                state.log("Active campaign excluded — switching...")
                state.request_switch()
        elif not exclude and not config.get_followed_only():
            if not farmer.is_running and _cookies_exist():
                run_async(farmer.run())
            elif farmer.is_running and farmer.watch_mode == "followed_fallback":
                state.request_switch()

        return jsonify({"ok": True, "excluded_campaigns": result["excluded"], "campaign_queue": result["queue"]})

    # ── Followed Channels Endpoints ──────────────────────────────

    @app.route("/api/followed")
    def api_followed():
        cache = _read_followed_cache()
        priority = config.get_followed_priority()
        if not cache["channels"] and _cookies_exist() and not _followed_refresh_state["running"]:
            if not config.FOLLOWED_CHANNELS_FILE.exists():
                _start_followed_refresh()
        with _followed_refresh_lock:
            refreshing = _followed_refresh_state["running"]
            fetched = _followed_refresh_state["fetched"]
            error = _followed_refresh_state["error"]
        return jsonify({
            "channels": _sort_followed_with_priority(cache["channels"], priority),
            "priority": priority,
            "updated_at": cache.get("updated_at"),
            "refreshing": refreshing,
            "fetched": fetched,
            "error": error,
        })

    @app.route("/api/followed/refresh", methods=["POST"])
    def api_followed_refresh():
        if not _cookies_exist():
            return jsonify({"ok": False, "error": "No cookies"}), 400
        _start_followed_refresh()
        with _followed_refresh_lock:
            return jsonify({
                "ok": True,
                "refreshing": _followed_refresh_state["running"],
                "fetched": _followed_refresh_state["fetched"],
            })

    @app.route("/api/followed/order", methods=["POST"])
    def api_followed_order():
        data = request.get_json(force=True)
        action = str(data.get("action") or "").strip().lower()
        slug = str(data.get("slug") or "").strip().lower()
        direction = str(data.get("direction") or "").strip().lower()
        if action not in ("add", "remove", "move", "clear") or (action in ("add", "remove", "move") and not slug):
            return jsonify({"error": "Invalid action"}), 400

        result = {}

        def _mutate(s):
            priority = config._clean_id_list(s.get("followed_priority"), lowercase=True)
            if action == "add":
                if slug not in priority:
                    priority.append(slug)
            elif action == "remove":
                priority = [x for x in priority if x != slug]
            elif action == "move" and slug in priority:
                idx = priority.index(slug)
                if direction == "up" and idx > 0:
                    priority[idx - 1], priority[idx] = priority[idx], priority[idx - 1]
                elif direction == "down" and idx < len(priority) - 1:
                    priority[idx + 1], priority[idx] = priority[idx], priority[idx + 1]
            elif action == "clear":
                priority = []
            s["followed_priority"] = priority
            result["priority"] = priority

        try:
            config.update_runtime_settings(_mutate)
        except Exception as e:
            return jsonify({"error": f"Failed to save followed priority: {e}"}), 500
        farmer._settings_cache = None

        if farmer.is_running and farmer.watch_mode == "followed_fallback":
            state.request_switch()

        return jsonify({"ok": True, "followed_priority": result["priority"]})

    @app.route("/api/followed/live")
    def api_followed_live():
        if not _cookies_exist():
            return jsonify({"channels": [], "priority": config.get_followed_priority()})
        force = request.args.get("refresh") in ("1", "true", "yes")
        now_ts = datetime.now(timezone.utc).timestamp()

        with _followed_live_lock:
            if not force and _followed_live_cache["fetched_at"] > 0 and (now_ts - _followed_live_cache["fetched_at"] < _FOLLOWED_LIVE_TTL):
                cached = list(_followed_live_cache["channels"])
                priority = config.get_followed_priority()
                return jsonify({
                    "channels": _sort_followed_with_priority(cached, priority),
                    "priority": priority,
                    "cached": True,
                })

            token = _read_session_token()
            cookie_hdr = load_cookie_header()
            if cookie_hdr and not farmer.client.cookie_header:
                farmer.client.cookie_header = cookie_hdr

            live = farmer.client.get_followed_channels(
                session_token=token,
                live_only=True,
                max_pages=100,
                page_delay=0.35,
            )
            if live is not None:
                _followed_live_cache["channels"] = live
                _followed_live_cache["fetched_at"] = now_ts
                channels = live
            else:
                channels = list(_followed_live_cache["channels"])

        priority = config.get_followed_priority()
        return jsonify({
            "channels": _sort_followed_with_priority(channels, priority),
            "priority": priority,
            "cached": False,
        })

    @app.route("/api/watch_channel", methods=["POST"])
    def api_watch_channel():
        data = request.get_json(force=True)
        action = str(data.get("action") or "").strip().lower()
        username = str(data.get("username") or "").strip()

        if action == "stop" or not username:
            farmer.clear_watch_override()
            if farmer.is_running:
                state.log("Manual watch stopped — returning to auto mode.")
                state.request_switch()
            return jsonify({"ok": True, "watch_override": None})

        if not re.match(r"^[a-zA-Z0-9_-]{1,50}$", username):
            return jsonify({"error": "Invalid username format"}), 400
        if not _cookies_exist():
            return jsonify({"error": "Cookies missing"}), 400

        farmer.set_watch_override(username)
        state.log(f"Manual watch selected: {username}")
        if farmer.is_running:
            state.request_switch()
        else:
            run_async(farmer.run())
        return jsonify({"ok": True, "watch_override": username})

    @app.route("/api/settings")
    def api_settings():
        return jsonify(load_settings())

    @app.route("/api/settings", methods=["POST"])
    def api_save_settings_route():
        data = request.get_json(force=True)
        current = load_settings()
        prev_queue = list(current.get("campaign_queue") or [])
        prev_proxy = current.get("proxy", "")
        prev_followed_only = bool(current.get("followed_only", False))
        updates = {}
        for key in DEFAULT_SETTINGS:
            if key in data:
                updates[key] = data[key]
        if "followed_only" in updates:
            updates["followed_only"] = bool(updates["followed_only"])
        if "campaign_queue" in updates:
            updates["campaign_queue"] = [str(x).strip() for x in (updates["campaign_queue"] or []) if str(x).strip()]
        if "excluded_campaigns" in updates:
            updates["excluded_campaigns"] = [str(x).strip() for x in (updates["excluded_campaigns"] or []) if str(x).strip()]
        if "followed_priority" in updates:
            updates["followed_priority"] = [str(x).strip().lower() for x in (updates["followed_priority"] or []) if str(x).strip()]
        try:
            saved = config.save_runtime_settings_fields(updates)
        except Exception as e:
            return jsonify({"error": f"Failed to save settings: {e}"}), 500
        merged = dict(DEFAULT_SETTINGS)
        merged.update(saved)
        farmer._settings_cache = None
        if merged.get("proxy", "") != prev_proxy:
            farmer.client.set_proxy(merged.get("proxy") or None)
        followed_only_changed = bool(merged.get("followed_only", False)) != prev_followed_only
        queue_changed = list(merged.get("campaign_queue") or []) != prev_queue
        if farmer.is_running:
            if followed_only_changed and farmer.watch_mode != "watch_override":
                state.request_switch()
            elif queue_changed and not bool(merged.get("followed_only", False)):
                state.request_switch()
        return jsonify({"ok": True, "settings": merged})

    @app.route("/api/test_proxy", methods=["POST"])
    def api_test_proxy():
        import urllib.request
        import urllib.error
        import socket
        import ipaddress
        from urllib.parse import urlparse

        data = request.get_json(force=True)
        proxy_url = data.get("proxy", "").strip()

        if not proxy_url:
            return jsonify({"ok": False, "error_code": "unknown", "detail": "Empty proxy URL"})

        try:
            parsed = urlparse(proxy_url)
            if parsed.scheme not in ("http", "https"):
                return jsonify({"ok": False, "error_code": "unknown", "detail": "Only http:// or https:// is supported"})
            if not parsed.hostname:
                return jsonify({"ok": False, "error_code": "unknown", "detail": "Invalid proxy URL format"})

            try:
                ip = ipaddress.ip_address(parsed.hostname)
                if ip.is_private or ip.is_loopback or ip.is_link_local:
                    return jsonify({"ok": False, "error_code": "unknown", "detail": "Private/loopback proxy addresses are not allowed"})
            except ValueError:
                if parsed.hostname in ("localhost", "127.0.0.1", "::1"):
                    return jsonify({"ok": False, "error_code": "unknown", "detail": "Localhost proxy addresses are not allowed"})
        except Exception:
            return jsonify({"ok": False, "error_code": "unknown", "detail": "Invalid proxy URL"})

        try:
            proxy_handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            opener = urllib.request.build_opener(proxy_handler)
            req = urllib.request.Request("https://httpbin.org/ip", headers={"User-Agent": "KickHarvest/1.0"})
            response = opener.open(req, timeout=10)
            result = json.loads(response.read().decode())
            return jsonify({"ok": True, "ip": result.get("origin", "unknown")})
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
        try:
            save_settings({"language": lang})
        except Exception as e:
            return jsonify({"error": f"Failed to save language: {e}"}), 500
        return jsonify({"ok": True, "lang": lang})

    @app.route("/api/cookies", methods=["POST", "DELETE"])
    def api_upload_cookies():
        if secret_cookies_present():
            return jsonify({"ok": False, "error_code": "locked"}), 403

        if request.method == "DELETE":
            if farmer.is_running:
                state.request_stop()
            for p in (config.COOKIES_TXT_FILE, config.COOKIES_FILE, config.FOLLOWED_CHANNELS_FILE):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
            with _followed_live_lock:
                _followed_live_cache["channels"] = []
                _followed_live_cache["fetched_at"] = 0.0
            farmer.client.cookie_header = None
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

        _atomic_write_text(config.COOKIES_TXT_FILE, content.strip() + "\n", mode=0o600)
        farmer.client.cookie_header = load_cookie_header()
        try:
            config.FOLLOWED_CHANNELS_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        with _followed_live_lock:
            _followed_live_cache["channels"] = []
            _followed_live_cache["fetched_at"] = 0.0
        _start_followed_refresh()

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
