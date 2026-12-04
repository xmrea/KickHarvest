import asyncio
import os
import random
import time
import logging
import json

logger = logging.getLogger("kick_miner.client")

CHROME_VERSION = "120"
# Client token for Kick WebSocket API (can be overridden via environment variable)
KICK_CLIENT_TOKEN = os.environ.get(
    "KICK_CLIENT_TOKEN",
    "e1393935a959b4020a4491574f6490129f678acdaa92760471263db43487f823",
)
BASE_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://kick.com",
    "Referer": "https://kick.com/",
    "DNT": "1",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "User-Agent": f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{CHROME_VERSION}.0.0.0 Safari/537.36",
}


class KickClient:
    def __init__(self, proxy=None):
        from src import config
        self.proxy = (
            proxy
            or os.environ.get("HTTPS_PROXY")
            or os.environ.get("HTTP_PROXY")
            or config.load_runtime_settings().get("proxy")
            or None
        )
        self.headers = dict(BASE_HEADERS)
        self.cookie_header = None  # Full cookie header for direct auth
        self._init_session()

    def set_proxy(self, proxy=None):
        """Update proxy and re-initialize TLS session."""
        from src import config
        self.proxy = (
            proxy
            or os.environ.get("HTTPS_PROXY")
            or os.environ.get("HTTP_PROXY")
            or config.load_runtime_settings().get("proxy")
            or None
        )
        self._init_session()

    def _init_session(self):
        """Initialize HTTP session with Chrome 120 TLS fingerprint."""
        try:
            import tls_client
            self.session = tls_client.Session(
                client_identifier="chrome_120",
                random_tls_extension_order=True
            )
            if self.proxy:
                self.session.proxies = {"https": self.proxy, "http": self.proxy}
            logger.info("Initialized tls_client session with Chrome 120 TLS fingerprint")
        except ImportError:
            logger.warning("tls_client not installed, falling back to http.client (no TLS fingerprint)")
            self.session = None

    def _request(self, url, extra_headers=None, timeout=10, retries=3):
        headers = dict(self.headers)
        if self.cookie_header and "kick.com" in url:
            headers["Cookie"] = self.cookie_header
        if extra_headers:
            headers.update(extra_headers)

        for attempt in range(retries):
            try:
                if self.session:
                    resp = self.session.get(url, headers=headers, timeout_seconds=timeout)
                    if resp.status_code == 200:
                        return resp.json()
                    if resp.status_code in (429, 502, 503, 504) and attempt < retries - 1:
                        retry_after = int(resp.headers.get("Retry-After", 0))
                        wait = max(retry_after, 1 + attempt * 2)
                        logger.warning(f"HTTP {resp.status_code}, retrying in {wait}s: {url}")
                        time.sleep(wait)
                        continue
                    logger.warning(f"HTTP {resp.status_code}: {url}")
                    return None
                else:
                    import http.client
                    import ssl
                    from urllib.parse import urlparse
                    parsed = urlparse(url)
                    path = parsed.path + ("?" + parsed.query if parsed.query else "")
                    _ssl_ctx = ssl.create_default_context()
                    conn = http.client.HTTPSConnection(parsed.hostname, context=_ssl_ctx, timeout=timeout)
                    conn.request("GET", path, headers=headers)
                    resp = conn.getresponse()
                    body = resp.read()
                    conn.close()
                    if resp.status == 200:
                        return json.loads(body)
                    if resp.status in (429, 502, 503, 504) and attempt < retries - 1:
                        wait = 1 + attempt * 2
                        logger.warning(f"HTTP {resp.status}, retrying in {wait}s: {url}")
                        time.sleep(wait)
                        continue
                    logger.warning(f"HTTP {resp.status}: {url}")
                    return None
            except Exception as e:
                if attempt < retries - 1:
                    time.sleep(1 + attempt * 2)
                    continue
                logger.error(f"Request failed after {retries} attempts: {e}")
                raise
        return None

    def get_random_stream(self, category_id, exclude=None):
        url = f"https://web.kick.com/api/v1/livestreams?limit=10&sort=viewer_count_desc&category_id={category_id}"
        exclude_set = {u.lower() for u in (exclude or []) if u}
        try:
            data = self._request(url)
            if data and "data" in data:
                streams = data["data"] if isinstance(data["data"], list) else data["data"].get("livestreams", [])
                if streams:
                    candidates = streams[:8]
                    random.shuffle(candidates)
                    fallback = None
                    for s in candidates:
                        ch = s.get("channel", s)
                        username = ch.get("slug")
                        channel_id = ch.get("id")
                        if username and channel_id:
                            if username.lower() not in exclude_set:
                                return {"username": username, "channel_id": channel_id}
                            if fallback is None:
                                fallback = {"username": username, "channel_id": channel_id}
                    return fallback
        except Exception as e:
            logger.error(f"Failed to get random stream: {e}")
        return None

    def get_ws_token(self, session_token):
        try:
            data = self._request(
                "https://websockets.kick.com/viewer/v1/token",
                extra_headers={
                    "Authorization": f"Bearer {session_token}",
                    "X-Client-Token": KICK_CLIENT_TOKEN,
                    "Sec-Fetch-Site": "same-site",
                },
            )
            if data:
                return data.get("data", {}).get("token")
        except Exception as e:
            logger.error(f"Failed to get WS token: {e}")
        return None

    def get_channel_info(self, username):
        """Get channel info including livestream_id and current category."""
        try:
            data = self._request(f"https://kick.com/api/v2/channels/{username}")
            if data:
                livestream = data.get("livestream")
                is_live = isinstance(livestream, dict) and livestream.get("is_live") is not False
                category_name = ""
                if isinstance(livestream, dict):
                    cats = livestream.get("categories") or []
                    if cats and isinstance(cats[0], dict):
                        category_name = cats[0].get("name") or ""
                return {
                    "channel_id": data.get("id"),
                    "livestream_id": livestream.get("id") if is_live else None,
                    "username": data.get("slug", username),
                    "is_live": is_live,
                    "category_name": category_name,
                    "viewer_count": livestream.get("viewer_count", 0) if is_live else 0,
                    "session_title": livestream.get("session_title") or "" if is_live else "",
                }
        except Exception as e:
            logger.error(f"Failed to get channel info for {username}: {e}")
        return None

    def get_followed_channels(
        self,
        session_token=None,
        live_only=False,
        max_pages=200,
        page_delay=2.0,
        progress_cb=None,
    ):
        """Fetch followed channels from Kick's cursor-paginated v2 endpoint.

        When live_only=True, stops as soon as the first offline channel is encountered
        (Kick returns live followed channels first). Returns None if page 0 fails.
        """
        extra_headers = {}
        if session_token:
            extra_headers["Authorization"] = f"Bearer {session_token}"

        cursor = 0
        seen = set()
        results = []

        for page in range(max_pages):
            url = f"https://kick.com/api/v2/channels/followed?cursor={cursor}"
            try:
                data = self._request(url, extra_headers=extra_headers or None, timeout=12)
            except Exception as e:
                logger.warning(f"Failed to fetch followed channels at cursor={cursor}: {e}")
                return None if page == 0 else results

            if not isinstance(data, dict):
                return None if page == 0 else results

            channels = data.get("channels")
            if not isinstance(channels, list) or not channels:
                break

            hit_offline = False
            for ch in channels:
                if not isinstance(ch, dict):
                    continue
                slug = str(ch.get("channel_slug") or ch.get("slug") or "").strip()
                if not slug:
                    continue
                is_live = bool(ch.get("is_live"))
                if live_only and not is_live:
                    hit_offline = True
                    break
                key = slug.lower()
                if key in seen:
                    continue
                seen.add(key)
                results.append({
                    "channel_id": ch.get("channel_id") or ch.get("id"),
                    "slug": slug,
                    "username": ch.get("user_username") or ch.get("username") or slug,
                    "is_live": is_live,
                    "viewer_count": int(ch.get("viewer_count") or 0),
                    "category_name": ch.get("category_name") or "",
                    "session_title": ch.get("session_title") or "",
                    "profile_picture": ch.get("profile_picture") or "",
                })

            if progress_cb:
                try:
                    progress_cb(len(results))
                except Exception:
                    pass

            if hit_offline or len(channels) < 5:
                break

            next_cursor = data.get("nextCursor")
            if next_cursor is None or next_cursor == cursor:
                break
            cursor = next_cursor
            if page_delay > 0:
                time.sleep(page_delay)

        return results

    def is_stream_valid(self, username, expected_category_id=None):
        """Return (valid, reason, category_name) for stream health & category tracking."""
        data = self._request(f"https://kick.com/api/v2/channels/{username}")
        if not isinstance(data, dict):
            return True, None, None

        ls = data.get("livestream")
        if not isinstance(ls, dict) or ls.get("is_live") is False:
            return False, "went offline", None

        cats = ls.get("categories") or []
        cat_name = cats[0].get("name") if cats and isinstance(cats[0], dict) else None

        if expected_category_id:
            if not any(str(c.get("id") or "") == str(expected_category_id) for c in cats):
                return False, "changed category", cat_name

        return True, None, cat_name

    async def connect_ws(
        self,
        channel_id,
        token,
        username,
        livestream_id=None,
        expected_category_id=None,
        periodic_cb=None,
        periodic_interval=240,
    ):
        import websockets
        from src.state import state

        if livestream_id is None:
            livestream_id = channel_id

        ws_url = f"wss://websockets.kick.com/viewer/v1/connect?token={token}"
        logger.info(f"Connecting to {username}'s stream (channel={channel_id}, livestream={livestream_id})...")

        extra_headers = {k: v for k, v in self.headers.items() if k.lower() != "host"}
        try:
            async with websockets.connect(
                ws_url,
                additional_headers=extra_headers,
                ping_interval=20,
                ping_timeout=10,
                close_timeout=5,
            ) as ws:
                await ws.send(json.dumps({"type": "channel_handshake", "data": {"message": {"channelId": channel_id}}}))

                await ws.send(json.dumps({
                    "type": "user_event",
                    "data": {"message": {
                        "name": "tracking.user.watch.livestream",
                        "channel_id": channel_id,
                        "livestream_id": int(livestream_id),
                    }},
                }))

                counter = 0
                last_user_event = time.time()
                last_cat_check = time.time()
                last_periodic = time.time()

                while not state.stop_signal and not state.switch_requested:
                    counter += 1

                    if counter % 2 == 0:
                        await ws.send(json.dumps({"type": "ping"}))
                    else:
                        await ws.send(json.dumps({
                            "type": "channel_handshake",
                            "data": {"message": {"channelId": channel_id}},
                        }))

                    try:
                        await asyncio.wait_for(ws.recv(), timeout=2)
                    except asyncio.TimeoutError:
                        pass
                    except Exception:
                        logger.warning("WS connection lost, reconnecting...")
                        break

                    now = time.time()
                    if now - last_user_event >= 60:
                        await ws.send(json.dumps({
                            "type": "user_event",
                            "data": {"message": {
                                "name": "tracking.user.watch.livestream",
                                "channel_id": channel_id,
                                "livestream_id": int(livestream_id),
                            }},
                        }))
                        logger.info(f"Sent user_event for {username}")
                        last_user_event = now

                        if now - last_cat_check >= 120:
                            last_cat_check = now
                            try:
                                loop = asyncio.get_running_loop()
                                valid, reason, cat_name = await loop.run_in_executor(
                                    None, self.is_stream_valid, username, expected_category_id
                                )
                                if not valid:
                                    state.log(f"{username} {reason}, switching streamer...")
                                    break
                                if expected_category_id is None and cat_name and cat_name != state.current_campaign:
                                    state.set_streamer(username, state.channel_type, cat_name)
                            except Exception:
                                pass

                        if periodic_cb is not None and (now - last_periodic >= periodic_interval):
                            last_periodic = now
                            try:
                                should_switch = await periodic_cb()
                                if should_switch:
                                    break
                            except Exception as e:
                                logger.debug(f"Periodic check error: {e}")

                    time_since_last = time.time() - last_user_event
                    if time_since_last < 60:
                        wait_time = 60 - time_since_last
                        while wait_time > 0 and not state.stop_signal and not state.switch_requested:
                            chunk = min(wait_time, 1)
                            await asyncio.sleep(chunk)
                            wait_time -= chunk
                            if wait_time <= 2:
                                break
                    else:
                        await asyncio.sleep(2)

                if state.stop_signal:
                    logger.info("Stop signal received, disconnecting WS...")
        except Exception as e:
            logger.error(f"WS Error: {e}")
        return False
