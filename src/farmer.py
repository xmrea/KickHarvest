import asyncio
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs, unquote
import http.client
import ssl
import concurrent.futures

from src.state import state
from src.client import KickClient
from src import config
from src.cookies import load_session_token, load_cookie_header

logger = logging.getLogger("kick_miner.farmer")

SETTINGS_FILE = str(config.DATA_DIR / "settings.json")

_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="http_worker")
_ssl_ctx = ssl.create_default_context()


async def _run_sync(func, *args, **kwargs):
    """Run a synchronous function in a thread pool to avoid blocking the event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, lambda: func(*args, **kwargs))


load_cookies = load_session_token


def _parse_dt(s):
    """Parse an ISO-8601 timestamp (supports trailing 'Z'). Returns aware datetime or None."""
    if s:
        try:
            dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return None


# ── Claim refusal: external account not linked ───────────────────
_PROVIDER_RE = re.compile(r"linked-accounts/([A-Za-z0-9_-]+)/callback")


def _provider_from_connect_url(url):
    try:
        parsed = urlparse(url)
        redirect = parse_qs(parsed.query).get("redirect_uri", [""])[0]
        m = _PROVIDER_RE.search(redirect) or _PROVIDER_RE.search(unquote(url))
        if m:
            return m.group(1).lower()
        labels = (parsed.hostname or "").lower().split(".")
        if len(labels) >= 2 and labels[-2]:
            return labels[-2]
    except Exception:
        pass
    return None


def _claim_needs_account(data):
    if not isinstance(data, dict):
        return None
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    if str(payload.get("type") or "").upper() != "INVALID_CLAIM":
        return None
    connect_url = payload.get("connect_url")
    if not isinstance(connect_url, str) or not connect_url:
        return "unknown"
    return _provider_from_connect_url(connect_url) or "unknown"


def _get_progress(cookies, client):
    """Fetch progress data and return campaign-level completion info."""
    token = cookies.get("session_token")
    if not token:
        return {}
    try:
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }
        data = client._request(
            "https://web.kick.com/api/v1/drops/progress",
            extra_headers=headers,
        )
        if not data:
            return {}
        progress_list = data if isinstance(data, list) else data.get("data", [])
        result = {}
        for item in progress_list:
            cid = str(item.get("campaign_id") or item.get("id", ""))
            progress_units = item.get("progress_units", 0)
            rewards_done = {}
            for r in item.get("rewards", []):
                rid = r.get("reward_id") or r.get("id", "")
                claimed = bool(r.get("claimed", False))
                required = r.get("required_units", 0)
                r_progress = r.get("progress", 0)
                rewards_done[rid] = {
                    "claimed": claimed,
                    "required": required,
                    "progress": r_progress,
                    "complete": claimed,
                }
            result[cid] = {
                "progress_units": progress_units,
                "rewards": rewards_done,
                "all_complete": all(rd["complete"] for rd in rewards_done.values()) if rewards_done else False,
            }
        return result
    except Exception as e:
        logger.debug(f"Progress fetch error: {e}")
        return {}


def _is_reward_ready(reward, campaign_progress):
    required = int(reward.get("required_units") or 0)
    if required <= 0:
        return False
    if int(campaign_progress or 0) >= required:
        return True
    r_prog = reward.get("progress")
    if r_prog is None:
        return False
    try:
        val = float(r_prog)
    except (TypeError, ValueError):
        return False
    return val >= 1.0 if val <= 1.0 else val >= required


def _is_reward_done(reward, campaign_id, progress_data, blocked=None):
    rid = str(reward.get("id") or reward.get("reward_id") or "")
    if reward.get("claimed") is True:
        return True
    if blocked and rid in blocked:
        return True
    cam_prog = progress_data.get(str(campaign_id), {})
    reward_prog = cam_prog.get("rewards", {}).get(rid, {})
    if reward_prog.get("complete"):
        return True
    probe = {
        "required_units": reward.get("required_units") or reward_prog.get("required") or 0,
        "progress": reward_prog.get("progress"),
    }
    return _is_reward_ready(probe, cam_prog.get("progress_units", 0))


def _classify_campaigns(campaigns, progress_data=None, blocked=None):
    if progress_data is None:
        progress_data = {}
    specific, general = [], []
    for c in campaigns:
        channels = c.get("channels", [])
        cid = str(c.get("id", ""))
        unclaimed = [r for r in c.get("rewards", []) if not _is_reward_done(r, cid, progress_data, blocked)]
        if not unclaimed:
            continue
        entry = {
            "campaign": c,
            "channels": [ch.get("slug") for ch in channels if ch.get("slug")],
            "unclaimed_count": len(unclaimed),
            "name": c.get("name", ""),
        }
        (specific if channels else general).append(entry)

    now = datetime.now(timezone.utc)

    def _min_watch_time(entry):
        rewards = entry["campaign"].get("rewards", [])
        units = [r.get("required_units", 0) for r in rewards if r.get("required_units", 0) > 0]
        return min(units) if units else float("inf")

    def _team_sort_key(entry):
        c = entry["campaign"]
        ends = _parse_dt(c.get("ends_at"))
        if ends:
            remaining = (ends - now).total_seconds()
            if remaining > 0:
                return (0, remaining, 0)
        watch = _min_watch_time(entry)
        if watch < float("inf"):
            return (1, watch, entry["unclaimed_count"])
        return (2, 0, entry["unclaimed_count"])

    specific.sort(key=_team_sort_key)
    general.sort(key=_team_sort_key)
    return specific, general


def _campaign_target_fields(campaign):
    return {
        "campaign_id": str(campaign.get("id") or ""),
        "campaign_ends_at": campaign.get("ends_at") or "",
        "reward_ids": [str(r.get("id")) for r in campaign.get("rewards", []) if r.get("id")],
    }


def _post_json(url, headers, body, timeout=10, client=None):
    def _parse(raw):
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    if client is not None and getattr(client, "session", None) is not None:
        try:
            req_headers = dict(headers)
            if getattr(client, "cookie_header", None) and "kick.com" in url:
                req_headers["Cookie"] = client.cookie_header
            resp = client.session.post(url, headers=req_headers, data=body, timeout_seconds=timeout)
            text = resp.text or ""
            if not (200 <= resp.status_code < 300):
                logger.warning(f"POST {url} returned {resp.status_code}: {text[:200]}")
            return resp.status_code, _parse(text)
        except Exception as e:
            logger.warning(f"tls_client POST failed, falling back: {e}")

    parsed = urlparse(url)
    path = parsed.path + ("?" + parsed.query if parsed.query else "")

    conn = None
    try:
        conn = http.client.HTTPSConnection(parsed.hostname, context=_ssl_ctx, timeout=timeout)
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        if not (200 <= resp.status < 300):
            logger.warning(f"POST {url} returned {resp.status}: {raw[:200]}")
        return resp.status, _parse(raw)
    except Exception as e:
        logger.error(f"POST request failed: {e}")
        return None, None
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _post_request(url, headers, body, timeout=10, client=None):
    status, data = _post_json(url, headers, body, timeout=timeout, client=client)
    if status is not None and 200 <= status < 300:
        return data if data is not None else {"ok": True}
    return None


class Farmer:
    def __init__(self):
        self.client = KickClient()
        self.is_running = False
        self._run_lock = asyncio.Lock()
        self._last_claim_check = 0
        self._claim_check_interval = 30
        self._claim_fail_cooldown = 300
        self._claim_failed_file = config.CLAIM_FAILED_FILE
        self._claim_failed_rewards = self._load_claim_failures()
        self._claim_blocked_file = config.CLAIM_BLOCKED_FILE
        self._blocked_lock = threading.Lock()
        self._claim_blocked = self._load_claim_blocked()
        self._claim_task = None
        self._settings_cache = None
        self._settings_cache_time = 0
        self._active_campaign_id = None
        self._active_streamer = None
        self._active_ends_at = None
        self._active_reward_ids = []
        self._last_progress_units = None
        self._last_progress_time = 0.0
        self._stalled_streamers = {}

        # Watch modes: "campaign" | "followed_fallback" | "watch_override" | None
        self.watch_mode = None
        self._override_lock = threading.Lock()
        self._watch_override = None  # username string or None

    def set_watch_override(self, username):
        uname = str(username or "").strip()
        if not uname:
            self.clear_watch_override()
            return
        with self._override_lock:
            self._watch_override = uname

    def clear_watch_override(self, expected_username=None):
        with self._override_lock:
            if expected_username is not None:
                cur = (self._watch_override or "").lower()
                if cur != expected_username.lower():
                    return False
            self._watch_override = None
            return True

    def get_watch_override(self):
        with self._override_lock:
            return self._watch_override

    @property
    def watch_override_username(self):
        with self._override_lock:
            return self._watch_override

    def _get_excluded_streamers(self):
        now = time.time()
        self._stalled_streamers = {u: exp for u, exp in self._stalled_streamers.items() if exp > now}
        return list(self._stalled_streamers.keys())

    def _load_claim_failures(self):
        try:
            if self._claim_failed_file.exists():
                with open(self._claim_failed_file) as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def _load_claim_blocked(self):
        try:
            if self._claim_blocked_file.exists():
                data = json.loads(self._claim_blocked_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception as e:
            logger.warning(f"Failed to load claim_blocked.json: {e}")
        return {}

    def _write_claim_blocked(self):
        try:
            tmp = self._claim_blocked_file.with_name(self._claim_blocked_file.name + ".tmp")
            tmp.write_text(json.dumps(self._claim_blocked, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._claim_blocked_file)
        except Exception as e:
            logger.warning(f"Failed to save claim_blocked.json: {e}")

    def blocked_reward_ids(self):
        with self._blocked_lock:
            return set(self._claim_blocked)

    def block_claim(self, reward_id, campaign_id, provider):
        with self._blocked_lock:
            self._claim_blocked[str(reward_id)] = {
                "provider": provider,
                "campaign_id": str(campaign_id or ""),
                "blocked_at": datetime.now(timezone.utc).isoformat(),
            }
            self._write_claim_blocked()
        self._clear_claim_failure(reward_id)

    def unblock_claim(self, reward_id):
        with self._blocked_lock:
            if self._claim_blocked.pop(str(reward_id), None) is None:
                return False
            self._write_claim_blocked()
            return True

    def _get_settings(self, max_age=10):
        now = time.time()
        if self._settings_cache is not None and now - self._settings_cache_time < max_age:
            return self._settings_cache
        try:
            with open(SETTINGS_FILE, "r") as f:
                self._settings_cache = json.load(f)
                self._settings_cache_time = now
        except Exception:
            self._settings_cache = {}
        return self._settings_cache

    def _save_claim_failure(self, reward_id):
        self._claim_failed_rewards[reward_id] = time.time()
        try:
            with open(self._claim_failed_file, "w") as f:
                json.dump(self._claim_failed_rewards, f)
        except Exception as e:
            logger.warning(f"Failed to save claim failure record: {e}")

    def _clear_claim_failure(self, reward_id):
        if reward_id not in self._claim_failed_rewards:
            return
        self._claim_failed_rewards.pop(reward_id, None)
        try:
            with open(self._claim_failed_file, "w") as f:
                json.dump(self._claim_failed_rewards, f)
        except Exception as e:
            logger.warning(f"Failed to update claim failure record: {e}")

    async def _interruptible_sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end and not state.stop_signal and not state.switch_requested:
            await asyncio.sleep(min(1.0, max(0.1, end - time.time())))

    async def _claim_checker(self, cookies):
        while self.is_running and not state.stop_signal:
            try:
                await asyncio.sleep(self._claim_check_interval)
                if self.is_running and not state.stop_signal:
                    await self._try_claim_rewards(cookies)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Claim checker error: {e}")

    async def _get_workable_campaign_ids(self, cookies):
        raw = await self._get_campaigns(cookies)
        if not raw:
            return set()
        progress_data = await _run_sync(_get_progress, cookies, self.client)
        blocked = self.blocked_reward_ids()
        excluded = set(config.get_excluded_campaigns())
        out = set()
        for camp in raw:
            cid = str(camp.get("id", ""))
            if not cid or cid in excluded:
                continue
            if any(not _is_reward_done(r, cid, progress_data, blocked) for r in camp.get("rewards", [])):
                out.add(cid)
        return out

    def _rank_live_followed(self, live_channels):
        priority = config.get_followed_priority()
        rank_map = {slug: idx for idx, slug in enumerate(priority)}
        return sorted(
            live_channels,
            key=lambda ch: (
                0 if ch["slug"].lower() in rank_map else 1,
                rank_map.get(ch["slug"].lower(), 999999),
            ),
        )

    async def _find_followed_fallback(self, cookies):
        """Return highest-priority live followed channel target dict, or None."""
        live = await _run_sync(
            self.client.get_followed_channels,
            cookies.get("session_token"),
            True,   # live_only (early-stop)
            100,
            0.35,
        )
        if not live:
            return None
        ordered = self._rank_live_followed(live)
        for pick in ordered:
            ch_info = await _run_sync(self.client.get_channel_info, pick["slug"])
            if ch_info and (not ch_info.get("is_live") or not ch_info.get("livestream_id")):
                continue
            category_name = (
                (ch_info or {}).get("category_name")
                or pick.get("category_name")
                or "Live"
            )
            return {
                "username": (ch_info or {}).get("username") or pick["slug"],
                "channel_id": (ch_info or {}).get("channel_id") or pick.get("channel_id"),
                "livestream_id": (ch_info or {}).get("livestream_id"),
                "campaign_name": category_name,
                "is_campaign_channel": False,
                "expected_category_id": None,
            }
        return None

    async def _find_followed_for_category(self, cookies, cat_name, stalled_set):
        """Find a live followed channel streaming the campaign's category, prioritized by followed_priority."""
        target_cat = str(cat_name or "").strip().lower()
        if not target_cat:
            return None
        live = await _run_sync(
            self.client.get_followed_channels,
            cookies.get("session_token"),
            True,   # live_only (early-stop)
            100,
            0.35,
        )
        if not live:
            return None
        matches = [
            ch for ch in live
            if ch.get("slug", "").lower() not in stalled_set
            and str(ch.get("category_name") or "").strip().lower() == target_cat
        ]
        if not matches:
            return None
        ordered = self._rank_live_followed(matches)
        for pick in ordered:
            ch_info = await _run_sync(self.client.get_channel_info, pick["slug"])
            if not ch_info or not ch_info.get("is_live") or not ch_info.get("livestream_id"):
                continue
            return {
                "username": ch_info.get("username") or pick["slug"],
                "channel_id": ch_info.get("channel_id") or pick.get("channel_id"),
                "livestream_id": ch_info.get("livestream_id"),
            }
        return None

    async def run(self):
        if self._run_lock.locked():
            state.log("Farmer is already running.")
            return
        async with self._run_lock:
            if self.is_running:
                state.log("Farmer is already running.")
                return
            state.clear_stop()
            self.is_running = True
        state.log("Farmer started for category: Auto (Smart Priority)")

        cookie_header = load_cookie_header()
        if cookie_header:
            self.client.cookie_header = cookie_header
            state.log("Loaded browser cookies for direct authentication.")

        try:
            while not state.stop_signal:
                try:
                    cookies = load_cookies()
                    if not cookies:
                        state.log("No cookies found. Waiting...")
                        await self._interruptible_sleep(30)
                        state.clear_switch()
                        continue

                    latest_header = load_cookie_header()
                    if latest_header and latest_header != self.client.cookie_header:
                        self.client.cookie_header = latest_header

                    # ── 0) Manual "Watch" Override Mode ─────────────────────────
                    ov_user = self.get_watch_override()
                    if ov_user:
                        ch_info = await _run_sync(self.client.get_channel_info, ov_user)
                        if not ch_info or not ch_info.get("is_live") or not ch_info.get("livestream_id"):
                            state.log(f"Followed streamer {ov_user} is offline, returning to auto mode.")
                            self.clear_watch_override(expected_username=ov_user)
                            state.clear_switch()
                            continue

                        subtitle = ch_info.get("category_name") or "Live"
                        target = {
                            "username": ch_info.get("username") or ov_user,
                            "channel_id": ch_info.get("channel_id"),
                            "livestream_id": ch_info.get("livestream_id"),
                            "campaign_name": subtitle,
                            "is_campaign_channel": False,
                            "expected_category_id": None,
                        }

                        self._claim_task = asyncio.create_task(self._claim_checker(cookies))
                        await self._farm_stream(
                            target,
                            cookies,
                            mode="watch_override",
                        )
                        if not state.switch_requested:
                            self.clear_watch_override(expected_username=ov_user)
                        state.clear_switch()
                        if self._claim_task:
                            self._claim_task.cancel()
                            try:
                                await self._claim_task
                            except asyncio.CancelledError:
                                pass
                            self._claim_task = None
                        continue

                    followed_only = config.get_followed_only()
                    raw_campaigns = []

                    # ── 1) Normal Campaign Flow (skipped in Followed-Only mode) ──
                    if not followed_only:
                        raw_campaigns = await self._get_campaigns(cookies)
                        excluded = set(config.get_excluded_campaigns())
                        progress_data = await _run_sync(_get_progress, cookies, self.client) if raw_campaigns else {}
                        blocked = self.blocked_reward_ids()

                        def _has_work(camp):
                            cid = str(camp.get("id", ""))
                            return any(not _is_reward_done(r, cid, progress_data, blocked) for r in camp.get("rewards", []))

                        workable_campaigns = [
                            c for c in raw_campaigns
                            if str(c.get("id", "")) not in excluded and _has_work(c)
                        ]

                        active_with_work = []
                        queue = config.get_campaign_queue()
                        if queue:
                            by_id = {str(c.get("id", "")): c for c in raw_campaigns}
                            new_queue = [
                                cid for cid in queue
                                if cid in by_id and cid not in excluded and _has_work(by_id[cid])
                            ]
                            if new_queue != queue:
                                removed_ids = {cid for cid in queue if cid not in new_queue}
                                for cid in queue:
                                    if cid not in new_queue:
                                        name = (by_id.get(cid) or {}).get("name") or cid[:12]
                                        state.log(f"Queued campaign finished/ended: {name} — moving on.")
                                config.update_runtime_settings(
                                    lambda s: s.__setitem__(
                                        "campaign_queue",
                                        [cid for cid in config._clean_id_list(s.get("campaign_queue")) if cid not in removed_ids],
                                    )
                                )
                                self._settings_cache = None
                                if not new_queue:
                                    state.log("Campaign queue completed — returning to Smart Priority.")
                            if new_queue:
                                active_with_work = [by_id[new_queue[0]]]

                        if not active_with_work:
                            active_with_work = workable_campaigns

                        if active_with_work:
                            target = await self._find_target_smart(active_with_work, cookies, progress_data)
                            if target:
                                self._claim_task = asyncio.create_task(self._claim_checker(cookies))
                                await self._farm_stream(target, cookies, mode="campaign")
                                state.clear_switch()
                                if self._claim_task:
                                    self._claim_task.cancel()
                                    try:
                                        await self._claim_task
                                    except asyncio.CancelledError:
                                        pass
                                    self._claim_task = None
                                continue
                            if state.switch_requested:
                                state.clear_switch()
                                continue

                    # ── 2) Followed Channels (Fallback or Followed-Only mode) ──
                    followed_target = await self._find_followed_fallback(cookies)
                    if followed_target:
                        watched_slug = followed_target["username"].lower()
                        if followed_only:
                            state.log(f"Followed-only mode — watching followed channel: {followed_target['username']}")
                        else:
                            state.log(f"No active drops — watching followed channel: {followed_target['username']}")

                        async def _check_fallback_switch():
                            if not config.get_followed_only():
                                workable = await self._get_workable_campaign_ids(cookies)
                                if workable:
                                    state.log("New campaign found! Switching to campaign farming...")
                                    state.request_switch()
                                    return True

                            priority = config.get_followed_priority()
                            if watched_slug in priority:
                                cur_rank = priority.index(watched_slug)
                            else:
                                cur_rank = len(priority)
                            if cur_rank > 0 and priority:
                                live = await _run_sync(
                                    self.client.get_followed_channels,
                                    cookies.get("session_token"),
                                    True,
                                    100,
                                    0.35,
                                )
                                if live:
                                    ordered = self._rank_live_followed(live)
                                    top_slug = ordered[0]["slug"].lower()
                                    top_rank = priority.index(top_slug) if top_slug in priority else len(priority)
                                    if top_rank < cur_rank:
                                        state.log(f"Higher priority followed channel {ordered[0]['slug']} is live! Switching...")
                                        state.request_switch()
                                        return True
                            return False

                        self._claim_task = asyncio.create_task(self._claim_checker(cookies))
                        await self._farm_stream(
                            followed_target,
                            cookies,
                            mode="followed_fallback",
                            periodic_cb=_check_fallback_switch,
                            periodic_interval=240,
                        )
                        state.clear_switch()
                        if self._claim_task:
                            self._claim_task.cancel()
                            try:
                                await self._claim_task
                            except asyncio.CancelledError:
                                pass
                            self._claim_task = None
                        continue

                    if followed_only:
                        state.log("Followed-only mode — no live followed channels. Waiting...")
                    elif not raw_campaigns:
                        state.log("No active campaigns found. Retrying in 60s...")
                    else:
                        state.log("All rewards completed and no live followed channels. Waiting...")

                    try:
                        await self._try_claim_rewards(cookies)
                    except Exception as e:
                        logger.debug(f"Idle claim check error: {e}")
                    await self._interruptible_sleep(60 if (followed_only or not raw_campaigns) else 120)
                    state.clear_switch()
                except Exception as e:
                    logger.exception("Error in farmer main loop iteration")
                    state.log(f"Iteration error: {e}, retrying in 60s...")
                    await self._interruptible_sleep(60)
                    state.clear_switch()
        except Exception as e:
            logger.exception("Farmer crashed")
            state.log(f"Fatal error: {e}")
        finally:
            self.is_running = False
            self.watch_mode = None
            if self._claim_task:
                self._claim_task.cancel()
            state.log("Farmer stopped.")

    async def _get_campaigns(self, cookies):
        try:
            data = await _run_sync(
                self.client._request,
                "https://web.kick.com/api/v1/drops/campaigns",
                extra_headers={"Authorization": f"Bearer {cookies.get('session_token')}"},
            )
            if not data:
                return []
            raw_active = [c for c in data.get("data", []) if c.get("status") == "active"]
            if not raw_active and data.get("data"):
                logger.info(f"No active campaigns ({len(data['data'])} total, all expired/upcoming)")
            return raw_active
        except Exception as e:
            logger.error(f"Failed to fetch campaigns: {e}")
        return []

    async def _find_target_smart(self, campaigns, cookies, progress_data=None):
        """Priority list -> Team streamers (followed priority first) -> Followed in category -> General random."""
        stalled = {u.lower() for u in self._get_excluded_streamers()}

        for username in state.get_priorities():
            if state.stop_signal or state.switch_requested:
                return None
            if username.lower() in stalled:
                continue
            try:
                data = await _run_sync(
                    self.client._request,
                    f"https://kick.com/api/v2/channels/{username}",
                )
                if data and data.get("livestream"):
                    state.log(f"Priority streamer {username} is live!")
                    return {"username": username, "channel_id": data.get("id"), "campaign_name": "Priority List"}
            except Exception:
                pass

        specific, general = _classify_campaigns(campaigns, progress_data, self.blocked_reward_ids())
        if specific:
            state.log(f"Smart priority: {len(specific)} Team drops, {len(general)} General drops")

        followed_pri = config.get_followed_priority()
        pri_rank = {slug: idx for idx, slug in enumerate(followed_pri)}
        fallback_team = None

        for entry in specific:
            if state.stop_signal or state.switch_requested:
                return None
            if str(entry["campaign"].get("id") or "") in set(config.get_excluded_campaigns()):
                continue
            team_channels = sorted(
                entry["channels"],
                key=lambda u: (0 if u.lower() in pri_rank else 1, pri_rank.get(u.lower(), 999999)),
            )
            for username in team_channels:
                if state.stop_signal or state.switch_requested:
                    return None
                try:
                    data = await _run_sync(
                        self.client._request,
                        f"https://kick.com/api/v2/channels/{username}",
                    )
                    if data and data.get("livestream"):
                        target = {
                            "username": username,
                            "channel_id": data.get("id"),
                            "campaign_name": entry["name"],
                            "is_campaign_channel": True,
                            "expected_category_id": (entry["campaign"].get("category") or {}).get("id"),
                        }
                        target.update(_campaign_target_fields(entry["campaign"]))
                        if str(target.get("campaign_id") or "") in set(config.get_excluded_campaigns()):
                            break
                        if username.lower() in stalled:
                            if fallback_team is None:
                                fallback_team = target
                            continue
                        state.log(f"Found Team streamer: {username} (live) → {entry['name']}")
                        return target
                except Exception:
                    continue

        if fallback_team is not None:
            if str(fallback_team.get("campaign_id") or "") not in set(config.get_excluded_campaigns()):
                state.log(f"Found Team streamer: {fallback_team['username']} (live) → {fallback_team['campaign_name']}")
                return fallback_team

        if general:
            if state.stop_signal or state.switch_requested:
                return None
            if str(general[0]["campaign"].get("id") or "") not in set(config.get_excluded_campaigns()):
                cat_id = str(general[0]["campaign"].get("category", {}).get("id", ""))
                cat_name = general[0]["campaign"].get("category", {}).get("name", "Unknown")
                if cat_id:
                    target = await self._find_followed_for_category(cookies, cat_name, stalled)
                    if target:
                        state.log(f"Found followed streamer for {cat_name}: {target['username']}")
                    else:
                        if specific:
                            state.log(f"No Team streamers live, falling back to random {cat_name} streamer")
                        else:
                            state.log(f"Searching random {cat_name} streamer...")
                        target = await _run_sync(self.client.get_random_stream, cat_id, list(stalled))
                    if target:
                        target.update(_campaign_target_fields(general[0]["campaign"]))
                        target["campaign_name"] = general[0]["name"]
                        target["is_campaign_channel"] = False
                        target["expected_category_id"] = cat_id
                        return target

        if campaigns:
            if state.stop_signal or state.switch_requested:
                return None
            if str(campaigns[0].get("id") or "") not in set(config.get_excluded_campaigns()):
                cat_id = str(campaigns[0].get("category", {}).get("id", ""))
                cat_name = campaigns[0].get("category", {}).get("name", "")
                if cat_id:
                    target = await self._find_followed_for_category(cookies, cat_name, stalled)
                    if not target:
                        target = await _run_sync(self.client.get_random_stream, cat_id, list(stalled))
                    if target:
                        target.update(_campaign_target_fields(campaigns[0]))
                        target["campaign_name"] = campaigns[0].get("name") or "Fallback"
                        target["is_campaign_channel"] = False
                        target["expected_category_id"] = cat_id
                        return target
        return None

    async def _farm_stream(self, target, cookies, mode="campaign", periodic_cb=None, periodic_interval=240):
        username = target["username"]
        if mode == "campaign" and target.get("campaign_id") and str(target["campaign_id"]) in set(config.get_excluded_campaigns()):
            state.log("Campaign was excluded before stream connect — skipping.")
            return

        is_campaign = target.get("is_campaign_channel", False)
        campaign_name = target.get("campaign_name", "Unknown")

        if mode == "watch_override":
            mode_label = "Watch"
        elif mode == "followed_fallback":
            mode_label = "Followed"
        elif is_campaign:
            mode_label = "Campaign"
        else:
            mode_label = "Fallback"

        state.log(f"Farming: {username} [{mode_label}]")
        state.set_streamer(username, mode_label, campaign_name)

        livestream_id = target.get("livestream_id")
        if not livestream_id:
            channel_info = await _run_sync(self.client.get_channel_info, username)
            if channel_info:
                livestream_id = channel_info.get("livestream_id")
                if mode in ("followed_fallback", "watch_override") and channel_info.get("category_name"):
                    state.set_streamer(username, mode_label, channel_info["category_name"])

        if livestream_id:
            state.log(f"Found livestream_id: {livestream_id}")
        else:
            state.log("Warning: Could not get livestream_id, using channel_id as fallback")

        token = await _run_sync(self.client.get_ws_token, cookies.get("session_token"))
        if not token:
            state.log("Failed to get connection token.")
            await self._interruptible_sleep(30)
            state.set_streamer(None)
            return

        self.watch_mode = mode
        if mode == "campaign":
            self._active_campaign_id = target.get("campaign_id") or None
            self._active_ends_at = _parse_dt(target.get("campaign_ends_at"))
            self._active_reward_ids = list(target.get("reward_ids") or [])
        else:
            self._active_campaign_id = None
            self._active_ends_at = None
            self._active_reward_ids = []

        self._active_streamer = username
        self._last_progress_units = None
        self._last_progress_time = time.time()

        try:
            await self.client.connect_ws(
                target["channel_id"],
                token,
                username,
                livestream_id,
                expected_category_id=target.get("expected_category_id"),
                periodic_cb=periodic_cb,
                periodic_interval=periodic_interval,
            )
        finally:
            self.watch_mode = None
            self._active_campaign_id = None
            self._active_streamer = None
            self._active_ends_at = None
            self._active_reward_ids = []
            state.set_streamer(None)

    def _active_campaign_finished(self, item, campaign_progress, blocked):
        rewards = {str(r.get("reward_id") or r.get("id")): r for r in item.get("rewards", [])}
        ids = self._active_reward_ids or list(rewards)
        if not ids:
            return False
        for rid in ids:
            r = rewards.get(rid)
            if r is None:
                return False
            if r.get("claimed") or rid in blocked or _is_reward_ready(r, campaign_progress):
                continue
            return False
        return True

    async def _try_claim_rewards(self, cookies):
        """Check progress, auto-claim completed rewards and daily challenges."""
        settings = self._get_settings()
        auto_claim = settings.get("auto_claim", True)

        token = cookies.get("session_token")
        if not token:
            return

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Origin": "https://kick.com",
            "Referer": "https://kick.com/",
        }

        try:
            blocked = self.blocked_reward_ids()
            data = await _run_sync(
                self.client._request,
                "https://web.kick.com/api/v1/drops/progress",
                extra_headers=headers,
            )

            progress_list = [] if not data else (data if isinstance(data, list) else data.get("data", []))
            saw_active_in_progress = False

            for item in progress_list:
                campaign_id = item.get("campaign_id") or item.get("id")
                campaign_progress = item.get("progress_units", 0)
                is_active = bool(
                    self.watch_mode == "campaign"
                    and self._active_campaign_id
                    and self._active_streamer
                    and str(campaign_id) == str(self._active_campaign_id)
                )
                if is_active:
                    saw_active_in_progress = True

                for r in item.get("rewards", []):
                    reward_id = r.get("reward_id") or r.get("id")
                    if r.get("claimed", False):
                        if reward_id and reward_id in blocked:
                            self.unblock_claim(reward_id)
                            blocked.discard(reward_id)
                        continue

                    if not (auto_claim and reward_id and campaign_id and _is_reward_ready(r, campaign_progress)):
                        continue
                    if reward_id in blocked:
                        continue

                    now = time.time()
                    if reward_id in self._claim_failed_rewards:
                        last_fail = self._claim_failed_rewards[reward_id]
                        if now - last_fail < self._claim_fail_cooldown:
                            continue

                    short_id = (reward_id or "")[:16]
                    state.log(f"Auto-claiming reward {short_id}...")
                    try:
                        claim_headers = {**headers, "Content-Type": "application/json"}
                        claim_body = json.dumps({
                            "campaign_id": campaign_id,
                            "reward_id": reward_id,
                        })
                        status, claim_data = await _run_sync(
                            _post_json,
                            "https://web.kick.com/api/v1/drops/claim",
                            headers=claim_headers,
                            body=claim_body,
                            client=self.client,
                        )
                        provider = _claim_needs_account(claim_data)
                        if provider:
                            self.block_claim(reward_id, campaign_id, provider)
                            blocked.add(reward_id)
                            state.log(f"✗ Reward {short_id}... needs a linked {provider} account — not retrying automatically")
                        elif status is not None and 200 <= status < 300:
                            r["claimed"] = True
                            state.log("✓ Claimed reward successfully!")
                            self._clear_claim_failure(reward_id)
                        else:
                            state.log("✗ Claim failed")
                            self._save_claim_failure(reward_id)
                    except Exception as e:
                        logger.error(f"Claim error: {e}")
                        self._save_claim_failure(reward_id)

                if is_active and not state.switch_requested:
                    if self._active_campaign_finished(item, campaign_progress, blocked):
                        state.log("Campaign complete! Switching to next...")
                        state.request_switch()
                    else:
                        units = int(campaign_progress or 0)
                        now_ts = time.time()
                        if self._last_progress_units is None or units > self._last_progress_units:
                            self._last_progress_units = units
                            self._last_progress_time = now_ts
                        elif now_ts - self._last_progress_time >= 180:
                            self._stalled_streamers[self._active_streamer.lower()] = now_ts + 600
                            state.log(f"No progress on {self._active_streamer} for 3 min, switching streamer...")
                            state.request_switch()

            if (
                self.watch_mode == "campaign"
                and self._active_campaign_id
                and self._active_streamer
                and not saw_active_in_progress
                and not state.switch_requested
            ):
                now_ts = time.time()
                if self._last_progress_units is None:
                    self._last_progress_units = 0
                    self._last_progress_time = now_ts
                elif now_ts - self._last_progress_time >= 180:
                    self._stalled_streamers[self._active_streamer.lower()] = now_ts + 600
                    state.log(f"No progress on {self._active_streamer} for 3 min, switching streamer...")
                    state.request_switch()

        except Exception as e:
            logger.debug(f"Claim check error: {e}")

        if auto_claim:
            await self._try_claim_daily_challenges(headers)

        if (
            self.watch_mode == "campaign"
            and self._active_streamer
            and self._active_ends_at
            and not state.switch_requested
            and datetime.now(timezone.utc) >= self._active_ends_at
        ):
            state.log("Campaign ended. Switching to next...")
            state.request_switch()

    async def _try_claim_daily_challenges(self, headers):
        """Auto-claim completed daily/weekly Kick challenges & reward cases."""
        try:
            data = await _run_sync(
                self.client._request,
                "https://web.kick.com/api/v1/gamification/challenges",
                extra_headers=headers,
            )
            challenges = data.get("data") if isinstance(data, dict) else []
            if not isinstance(challenges, list):
                return
            now = time.time()
            for ch in challenges:
                if not isinstance(ch, dict):
                    continue
                cid = str(ch.get("id") or "")
                status = str(ch.get("status") or "").lower()
                cond = ch.get("condition") if isinstance(ch.get("condition"), dict) else {}
                prog = cond.get("progress", 0) or 0
                thresh = cond.get("threshold", 0) or 0
                fail_key = f"challenge:{cid}"
                if not cid or thresh <= 0:
                    continue
                if status == "claimed" or prog < thresh:
                    self._clear_claim_failure(fail_key)
                    continue
                was_failed = fail_key in self._claim_failed_rewards
                if was_failed and now - self._claim_failed_rewards[fail_key] < 1800:
                    continue
                name = ch.get("name") or cid[:12]
                if not was_failed:
                    state.log(f"Auto-claiming daily challenge: {name}...")
                claim_headers = {**headers, "Content-Type": "application/json"}
                resp = await _run_sync(
                    _post_request,
                    f"https://web.kick.com/api/v1/gamification/challenges/{cid}/claim",
                    headers=claim_headers,
                    body="{}",
                    client=self.client,
                )
                if resp is not None:
                    state.log(f"✓ Claimed daily challenge: {name}!")
                    self._clear_claim_failure(fail_key)
                else:
                    if not was_failed:
                        state.log(f"✗ Daily challenge claim failed: {name}")
                    self._save_claim_failure(fail_key)
        except Exception as e:
            logger.debug(f"Daily challenge check error: {e}")


farmer = Farmer()
