from __future__ import annotations

import asyncio
from collections.abc import Iterable
import hashlib
import hmac
import json
import time
from typing import Any
import uuid

from aiohttp import ClientError, ClientSession

from .const import DEFAULT_ENDPOINT, DP_LOG_SPACING_SECONDS, LOCK_CODE

# Public Smart Life Android app keys, not user secrets. Published in
# https://github.com/Apollon77/ioBroker.tuya/blob/dc8d799a9f292f573ec03ed994ab96a7ff7326f8/lib/appcloud.js#L51-L54
# https://github.com/blakadder/tuya-uncover/blob/6f351c4f689d1dc8207ff690e190e261997ffefa/uncover.py#L42-L43
# Signing key layout: https://github.com/nalajcie/tuya-sign-hacking
APP_KEY = "ekmnwp9f5pnh3trdtpgy"
APP_SECRET = "r3me7ghmxjevrvnpemwmhw3fxtacphyg"
APP_SECRET_2 = "jfg5rs5kkmrj5mxahugvucrsvw43t48x"
APP_CERT = (
    "0F:C3:61:99:9C:C0:C3:5B:A8:AC:A5:7D:AA:55:93:A2:"
    "0C:F5:57:27:70:2E:A8:5A:D7:B3:22:89:49:F8:88:FE"
)
SIGNING_KEY = f"{APP_CERT}_{APP_SECRET_2}_{APP_SECRET}"
SIGNED_PARAMETERS = frozenset(
    {
        "a",
        "v",
        "lat",
        "lon",
        "lang",
        "deviceId",
        "imei",
        "imsi",
        "appVersion",
        "ttid",
        "isH5",
        "h5Token",
        "os",
        "clientId",
        "postData",
        "time",
        "requestId",
        "n4h5",
        "sid",
        "sp",
        "et",
    }
)


class SmartLifeError(Exception):
    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class SmartLifeAuthError(SmartLifeError):
    pass


class SmartLifeApi:
    def __init__(
        self,
        session: ClientSession,
        email: str,
        country_code: str,
        *,
        sid: str = "",
        endpoint: str = DEFAULT_ENDPOINT,
    ) -> None:
        self._session = session
        self.email = email
        self.country_code = country_code
        self.sid = sid
        self.endpoint = _normalise_endpoint(endpoint)
        self._device_id = "a" * 44
        self._group_ids: dict[str, str] = {}
        self.ecode = ""
        self.partner_identity = ""
        self._log_lock = asyncio.Lock()
        self._log_next = 0.0

    async def async_send_otp(self) -> None:
        await self._async_request(
            "thing.m.user.email.code.send",
            {
                "email": self.email,
                "countryCode": self.country_code,
                "type": 1,
            },
        )

    async def async_login_otp(self, code: str) -> tuple[str, str]:
        result = await self._async_request(
            "thing.m.user.email.code.login",
            {
                "email": self.email,
                "code": code.strip(),
                "countryCode": self.country_code,
            },
        )
        if not isinstance(result, dict) or not (sid := result.get("sid")):
            raise SmartLifeError("Smart Life returned no session")
        self.sid = str(sid)
        self.ecode = str(result.get("ecode") or "")
        self.partner_identity = str(result.get("partnerIdentity") or "")
        domain = result.get("domain") or {}
        self.endpoint = _normalise_endpoint(domain.get("mobileApiUrl") or self.endpoint)
        return self.sid, self.endpoint

    async def async_get_intercoms(self) -> dict[str, dict[str, Any]]:
        locations = await self._async_request("tuya.m.location.list", version="2.1")
        devices: list[dict[str, Any]] = []
        for location in locations or []:
            group_id = location.get("groupId") or location.get("gid")
            if group_id is None:
                continue
            items = await self._async_request(
                "tuya.m.my.group.device.list",
                version="2.0",
                extra={"gid": str(group_id)},
            )
            for item in items or []:
                if device_id := item.get("devId") or item.get("id"):
                    self._group_ids[str(device_id)] = str(group_id)
            devices.extend(items or [])
        devices.extend(await self._async_request("tuya.m.my.shared.device.list") or [])

        found: dict[str, dict[str, Any]] = {}
        # A product's devices share its schema, so one lockless device rules out the rest
        lockless: set[str] = set()
        for device in devices:
            device_id = device.get("devId") or device.get("id")
            product_id = device.get("productId")
            if not device_id or product_id in lockless:
                continue
            detail = await self.async_get_device(str(device_id))
            if lock_dps(detail.get("schema")):
                found[str(device_id)] = detail
            elif product_id:
                lockless.add(product_id)
        return found

    async def async_get_device(self, device_id: str) -> dict[str, Any]:
        result = await self._async_request(
            "tuya.m.device.get",
            {"devId": device_id, "gwId": device_id},
        )
        if not isinstance(result, dict):
            raise SmartLifeError("Smart Life returned no device data")
        return result

    async def async_get_dp_log(
        self, device_id: str, dp_ids: Iterable[int], limit: int = 20
    ) -> list[tuple[int, int]]:
        """Newest reports of these DPs as (dp, unix time), from Smart Life's device log."""
        # Rejects calls closer than ~1 s with FREQUENCY_LIMIT_ERROR
        async with self._log_lock:
            if (wait := self._log_next - time.monotonic()) > 0:
                await asyncio.sleep(wait)
            try:
                result = await self._async_request(
                    "tuya.m.smart.operate.all.log",
                    {
                        "devId": device_id,
                        "dpIds": ",".join(str(dp) for dp in sorted(dp_ids)),
                        "offset": 0,
                        "limit": limit,
                        "startTime": "",
                        "endTime": "",
                        "sortType": "DESC",
                    },
                )
            finally:
                self._log_next = time.monotonic() + DP_LOG_SPACING_SECONDS
        reports: list[tuple[int, int]] = []
        if not isinstance(result, dict):
            return reports
        for item in result.get("dps") or []:
            try:
                reports.append((int(item["dpId"]), int(item["timeStamp"])))
            except (KeyError, TypeError, ValueError):
                continue
        return reports

    async def async_publish_dp(self, device_id: str, dp_id: int, value: Any) -> Any:
        group_id = self._group_ids.get(device_id)
        if group_id is None:
            locations = await self._async_request("tuya.m.location.list", version="2.1")
            for location in locations or []:
                candidate = location.get("groupId") or location.get("gid")
                if candidate is None:
                    continue
                items = await self._async_request(
                    "tuya.m.my.group.device.list",
                    version="2.0",
                    extra={"gid": str(candidate)},
                )
                for item in items or []:
                    item_id = item.get("devId") or item.get("id")
                    if item_id is not None:
                        self._group_ids[str(item_id)] = str(candidate)
                if device_id in self._group_ids:
                    break
            group_id = self._group_ids.get(device_id)
        if group_id is None:
            raise SmartLifeError("Smart Life intercom group was not found")
        return await self._async_request(
            "thing.m.device.dp.publish",
            {
                "devId": device_id,
                "gwId": device_id,
                "dps": json.dumps({str(dp_id): value}, separators=(",", ":")),
                "reason": "offline_device",
            },
            version="2.0",
            extra={"gid": group_id},
        )

    async def _async_request(
        self,
        action: str,
        data: Any = None,
        *,
        version: str = "1.0",
        extra: dict[str, Any] | None = None,
    ) -> Any:
        params = {
            "a": action,
            "v": version,
            "time": int(time.time()),
            "deviceId": self._device_id,
            "os": "Android",
            "lang": "en",
            "clientId": APP_KEY,
            "et": "0.0.1",
            "ttid": "smart_life",
            "appVersion": "3.8.5",
            "requestId": str(uuid.uuid4()),
            "sid": self.sid,
        }
        if data is not None:
            params["postData"] = json.dumps(data, separators=(",", ":"))
        if extra:
            params.update(extra)
        params["sign"] = _signature(params)

        try:
            async with self._session.get(
                self.endpoint, params=params, timeout=20
            ) as response:
                response.raise_for_status()
                body = await response.json(content_type=None)
        except (ClientError, TimeoutError) as err:
            raise SmartLifeError(f"Smart Life cloud unavailable: {err}") from err

        if body.get("success"):
            return body.get("result")
        code = str(body.get("errorCode") or "")
        message = str(body.get("errorMsg") or "Smart Life request failed")
        if any(
            marker in f"{code} {message}".upper()
            for marker in ("SESSION", "SID", "LOGIN", "TOKEN")
        ):
            raise SmartLifeAuthError(message, code)
        raise SmartLifeError(message, code)


def _normalise_endpoint(endpoint: str) -> str:
    endpoint = endpoint.rstrip("/")
    return endpoint if endpoint.endswith("/api.json") else f"{endpoint}/api.json"


def schema_items(schema: Any) -> list[Any]:
    """A device schema's DP items; Smart Life sends it as a list or a JSON string."""
    if isinstance(schema, str):
        try:
            schema = json.loads(schema)
        except (TypeError, json.JSONDecodeError):
            return []
    return schema if isinstance(schema, list) else []


def dp_ids(schema: Any) -> dict[str, int]:
    """DP code -> id."""
    return {
        str(item["code"]): int(item["id"])
        for item in schema_items(schema)
        if isinstance(item, dict)
        and item.get("code")
        and str(item.get("id", "")).isdigit()
    }


def lock_dps(schema: Any) -> dict[int, str]:
    """Entrance relays in a device schema, in code order: DP id -> the vendor's name."""
    locks = sorted(
        (item for item in schema_items(schema) if _is_lock(item)),
        # accessory_lock, accessory_lock2, ..., accessory_lock10
        key=lambda item: (len(item["code"]), item["code"]),
    )
    return {int(item["id"]): str(item.get("name") or "").strip() for item in locks}


def _is_lock(item: Any) -> bool:
    if not isinstance(item, dict) or not str(item.get("id", "")).isdigit():
        return False
    code = str(item.get("code") or "")
    suffix = code.removeprefix(LOCK_CODE)
    prop = item.get("property")
    return (
        code.startswith(LOCK_CODE)
        and (not suffix or suffix.isdigit())
        and "w" in str(item.get("mode") or "")
        and isinstance(prop, dict)
        and prop.get("type") == "bool"
    )


def _signature(params: dict[str, Any]) -> str:
    values = {
        key: str(value)
        for key, value in params.items()
        if key in SIGNED_PARAMETERS and value != ""
    }
    if post_data := values.get("postData"):
        digest = hashlib.md5(post_data.encode()).hexdigest()
        values["postData"] = digest[8:16] + digest[0:8] + digest[24:32] + digest[16:24]
    message = "||".join(f"{key}={values[key]}" for key in sorted(values))
    return hmac.new(SIGNING_KEY.encode(), message.encode(), hashlib.sha256).hexdigest()
