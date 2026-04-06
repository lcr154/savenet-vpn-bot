"""
xui_api.py - 3X-UI panel REST API client.
Manages VPN clients (VLESS + Reality) via the 3X-UI admin API.
"""

import uuid
import json
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict

import aiohttp

logger = logging.getLogger(__name__)


class XUIApi:
    def __init__(self, base_url: str, username: str, password: str, inbound_id: int,
                 server_host: str, server_port: int):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.inbound_id = inbound_id
        self.server_host = server_host
        self.server_port = server_port
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        """Return active aiohttp session with unsafe CookieJar for IP addresses."""
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(ssl=False)
            jar = aiohttp.CookieJar(unsafe=True)
            self._session = aiohttp.ClientSession(connector=connector, cookie_jar=jar)
        return self._session

    async def login(self) -> bool:
        session = await self._get_session()
        try:
            resp = await session.post(
                f"{self.base_url}/login",
                json={"username": self.username, "password": self.password},
                timeout=aiohttp.ClientTimeout(total=15),
            )
            data = await resp.json(content_type=None)
            if data.get("success"):
                logger.info("3X-UI: authentication successful")
                return True
            logger.warning("3X-UI: authentication failed: %s", data)
            return False
        except Exception as e:
            logger.error("3X-UI login error: %s", e)
            return False

    async def _request(self, method: str, path: str, **kwargs) -> Optional[Dict]:
        session = await self._get_session()
        url = f"{self.base_url}{path}"
        for attempt in range(2):
            try:
                resp = await session.request(
                    method, url,
                    timeout=aiohttp.ClientTimeout(total=20),
                    **kwargs
                )
                if resp.status == 401 and attempt == 0:
                    await self.login()
                    continue
                try:
                    return await resp.json(content_type=None)
                except Exception:
                    text = await resp.text()
                    logger.error("3X-UI non-JSON response [%s %s]: status=%s body=%s",
                                 method, path, resp.status, text[:200])
                    return None
            except Exception as e:
                logger.error("3X-UI request error [%s %s]: %s", method, path, e)
                return None
        return None

    def _make_client_id(self) -> str:
        return str(uuid.uuid4())

    async def add_client(self, telegram_id: int, days: int = 30) -> Optional[Dict]:
        """Create a new VLESS client in the 3X-UI inbound. Returns client_id and vless_key."""
        client_id = self._make_client_id()
        email = f"tg_{telegram_id}_{uuid.uuid4().hex[:6]}"
        expire_ms = int(
            (datetime.utcnow() + timedelta(days=days)).timestamp() * 1000
        )

        payload = {
            "id": self.inbound_id,
            "settings": json.dumps({
                "clients": [{
                    "id": client_id,
                    "alterId": 0,
                    "email": email,
                    "limitIp": 0,
                    "totalGB": 0,
                    "expiryTime": expire_ms,
                    "enable": True,
                    "flow": "xtls-rprx-vision",
                    "tgId": str(telegram_id),
                    "subId": "",
                }]
            })
        }

        data = await self._request("POST", "/panel/api/inbounds/addClient", json=payload)
        if not data or not data.get("success"):
            logger.error("3X-UI addClient failed: %s", data)
            return None

        # Restart xray so the new client becomes available
        restart_resp = await self._request("POST", "/panel/api/server/restartXrayService")
        if restart_resp and restart_resp.get("success"):
            logger.info("3X-UI: xray restarted after addClient for %s", email)
        else:
            logger.warning("3X-UI: xray restart failed after addClient: %s", restart_resp)

        vless_key = await self._build_vless_key(client_id, email)
        return {"client_id": client_id, "vless_key": vless_key, "email": email}

    async def _build_vless_key(self, client_id: str, email: str) -> str:
        """Build VLESS connection string by reading inbound Reality settings."""
        data = await self._request("GET", f"/panel/api/inbounds/get/{self.inbound_id}")
        if data and data.get("success") and data.get("obj"):
            obj = data["obj"]
            try:
                stream_settings = json.loads(obj.get("streamSettings", "{}"))
                reality_settings = stream_settings.get("realitySettings", {})
                public_key = reality_settings.get("settings", {}).get("publicKey", "")
                short_id = (reality_settings.get("shortIds") or [""])[0]
                sni = (reality_settings.get("serverNames") or [self.server_host])[0]
                fingerprint = reality_settings.get("settings", {}).get("fingerprint", "chrome")
                spider_x = reality_settings.get("settings", {}).get("spiderX", "/")

                if public_key:
                    params = (
                        f"type=tcp&security=reality"
                        f"&pbk={public_key}&fp={fingerprint}"
                        f"&sni={sni}&sid={short_id}"
                        f"&spx={spider_x}&flow=xtls-rprx-vision"
                    )
                    return (
                        f"vless://{client_id}@{self.server_host}:{self.server_port}"
                        f"?{params}#{email}"
                    )
            except Exception as e:
                logger.error("Error building vless key from inbound: %s", e)

        # Fallback with placeholder values
        params = (
            "type=tcp&security=reality"
            "&pbk=YOUR_PUBLIC_KEY"
            "&fp=chrome&sni=www.example.com"
            "&sid=0000000000&spx=/&flow=xtls-rprx-vision"
        )
        return (
            f"vless://{client_id}@{self.server_host}:{self.server_port}"
            f"?{params}#{email}"
        )

    async def get_client_stat(self, email: str) -> Optional[Dict]:
        data = await self._request("GET", f"/panel/api/inbounds/getClientTraffics/{email}")
        if data and data.get("success"):
            return data.get("obj")
        return None

    async def delete_client(self, client_id: str) -> bool:
        data = await self._request(
            "POST",
            f"/panel/api/inbounds/{self.inbound_id}/delClient/{client_id}",
        )
        return bool(data and data.get("success"))

    async def update_client_expire(self, client_id: str, email: str, days: int) -> bool:
        expire_ms = int(
            (datetime.utcnow() + timedelta(days=days)).timestamp() * 1000
        )
        payload = {
            "id": self.inbound_id,
            "settings": json.dumps({
                "clients": [{
                    "id": client_id,
                    "email": email,
                    "expiryTime": expire_ms,
                    "enable": True,
                    "flow": "xtls-rprx-vision",
                    "totalGB": 0,
                    "limitIp": 0,
                }]
            })
        }
        data = await self._request(
            "POST",
            f"/panel/api/inbounds/updateClient/{client_id}",
            json=payload
        )
        return bool(data and data.get("success"))

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
