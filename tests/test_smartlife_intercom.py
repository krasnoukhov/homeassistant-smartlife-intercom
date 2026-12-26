import asyncio
from datetime import UTC, datetime
import hashlib
import json
import os
import struct
import sys
import time
from unittest.mock import AsyncMock, MagicMock, PropertyMock, call, patch

from conftest import CONFIG
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er

sys.path.insert(0, str(CONFIG))

from custom_components.smartlife_intercom import (
    bridge as bridge_module,
    coordinator as coordinator_module,
)
from custom_components.smartlife_intercom.api import (
    SmartLifeApi,
    SmartLifeError,
    dp_ids,
    lock_dps,
)
from custom_components.smartlife_intercom.bridge import (
    CameraBridge,
    _relay_to_bridge,
    bridge_arch,
)
from custom_components.smartlife_intercom.const import (
    BRIDGE_SHA256,
    CAMERA_BRIDGE_PORT,
    CAMERA_PORT,
    CAMERA_PROXY_HOST,
    CAMERA_PROXY_PORT,
    CONF_COUNTRY_CODE,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_ECODE,
    CONF_ENDPOINT,
    CONF_PARTNER_IDENTITY,
    CONF_SID,
    DOMAIN,
)
from custom_components.smartlife_intercom.frozen import lost_ring_at
from custom_components.smartlife_intercom.rtsp import PcmToMuLaw, relay_from_bridge

# The real one; the dp_log fixture patches the class
GET_DP_LOG = SmartLifeApi.async_get_dp_log

LOCK_DOOR = 148
LOCK_GATE = 232


def _dp(dp_id: int, code: str, name: str, mode: str = "rw", kind: str = "bool") -> dict:
    return {
        "id": dp_id,
        "code": code,
        "name": name,
        "mode": mode,
        "type": "obj",
        "property": {"type": kind},
    }


DEVICE_ID = "bf00000000000000000000"
# Trimmed from the ABLE Diamond WF-FHD's private schema
DEVICE = {
    "devId": DEVICE_ID,
    "productId": "d6m0i6jru5m3wmta",
    "name": "Intercom",
    "isOnline": True,
    "verSw": "V1.3.1",
    "schema": [
        _dp(136, "doorbell_active", "门铃-呼叫", "ro", "string"),
        _dp(148, "accessory_lock", "Door"),
        _dp(232, "accessory_lock2", "Gate"),
        _dp(233, "ipc_doorlock_01", "1门开锁", kind="string"),
    ],
    "dps": {"148": False, "232": False},
}
DEVICE_SCHEMA_STRING = {**DEVICE, "schema": json.dumps(DEVICE["schema"])}
# The ABLE's SD card DPs, as reported with a 16 GB card in it
DEVICE_SD = {
    **DEVICE,
    "schema": [
        *DEVICE["schema"],
        _dp(109, "sd_storge", "获取存储卡容量", "ro", "string"),
        _dp(110, "sd_status", "存储卡状态", "ro", "value"),
        _dp(111, "sd_format", "存储卡格式化"),
    ],
    "dps": {**DEVICE["dps"], "109": "15538176|1113088|14425088", "110": 1},
}
# The ABLE's ring DPs, and the one it reports only when it starts
DEVICE_RINGS = {
    **DEVICE_SD,
    "schema": [
        *DEVICE_SD["schema"],
        _dp(154, "doorbell_pic", "", "ro", "raw"),
        _dp(185, "alarm_message", "", "ro", "raw"),
        _dp(231, "ipc_c_switch_channel", "", "rw", "string"),
        _dp(240, "access_lock_support", "", "ro", "string"),
    ],
}
# Another vendor's monitor: one relay, factory name
OTHER_ID = "bf11111111111111111111"
OTHER = {
    "devId": OTHER_ID,
    "productId": "otherproduct0000",
    "name": "Intercom",
    "isOnline": True,
    "schema": [_dp(150, "accessory_lock", "开锁")],
    "dps": {"150": False},
}


@pytest.fixture(autouse=True)
def dp_log():
    """Smart Life's DP log; empty unless a test fills it."""
    with patch.object(
        SmartLifeApi, "async_get_dp_log", new=AsyncMock(return_value=[])
    ) as log:
        yield log


@pytest.fixture(autouse=True)
def custom_component(hass: HomeAssistant):
    # iflh's runner gives hass a temp config dir; in this repo sys.path finds it
    link = hass.config.path("custom_components")
    if os.path.isdir(hass.config.config_dir) and not os.path.lexists(link):
        os.symlink(CONFIG / "custom_components", link)


async def test_api_publishes_raw_lock_dp() -> None:
    api = SmartLifeApi(AsyncMock(), "user@example.com", "380", sid="session")
    api._async_request = AsyncMock(return_value=True)
    api._group_ids[DEVICE_ID] = "12345678"

    assert await api.async_publish_dp(DEVICE_ID, LOCK_GATE, True) is True
    api._async_request.assert_awaited_once_with(
        "thing.m.device.dp.publish",
        {
            "devId": DEVICE_ID,
            "gwId": DEVICE_ID,
            "dps": '{"232":true}',
            "reason": "offline_device",
        },
        version="2.0",
        extra={"gid": "12345678"},
    )


async def test_api_discovers_group_before_raw_lock_dp() -> None:
    api = SmartLifeApi(AsyncMock(), "user@example.com", "380", sid="session")
    api._async_request = AsyncMock(
        side_effect=[
            [{"groupId": 12345678}],
            [{"devId": DEVICE_ID}],
            True,
        ]
    )

    assert await api.async_publish_dp(DEVICE_ID, LOCK_DOOR, True) is True
    assert api._async_request.await_args_list[-1].kwargs == {
        "version": "2.0",
        "extra": {"gid": "12345678"},
    }


async def test_intercom_discovery_accepts_schema_json_string() -> None:
    api = SmartLifeApi(AsyncMock(), "user@example.com", "380", sid="session")
    api._async_request = AsyncMock(
        side_effect=[
            [{"groupId": 1, "name": "Home"}],
            [{"devId": DEVICE_ID, "productId": "d6m0i6jru5m3wmta"}],
            [],
            DEVICE_SCHEMA_STRING,
        ]
    )

    assert await api.async_get_intercoms() == {DEVICE_ID: DEVICE_SCHEMA_STRING}


async def test_intercom_discovery_finds_any_product_with_a_lock() -> None:
    plug = {"productId": "plug", "schema": [_dp(1, "switch_1", "Switch")]}
    api = SmartLifeApi(AsyncMock(), "user@example.com", "380", sid="session")
    api._async_request = AsyncMock(
        side_effect=[
            [{"groupId": 1, "name": "Home"}],
            [
                {"devId": "plug1", "productId": "plug"},
                {"devId": "plug2", "productId": "plug"},
                {"devId": OTHER_ID, "productId": "otherproduct0000"},
            ],
            [],
            plug,
            OTHER,
        ]
    )

    assert await api.async_get_intercoms() == {OTHER_ID: OTHER}
    # The second plug shares the first one's schema, so it isn't fetched
    fetched = [
        c.args[1]["devId"]
        for c in api._async_request.await_args_list
        if c.args[0] == "tuya.m.device.get"
    ]
    assert fetched == ["plug1", OTHER_ID]


def test_lock_dps_keeps_writable_bool_accessory_locks_in_code_order() -> None:
    schema = [
        _dp(300, "accessory_lock10", "Lock ten"),
        _dp(232, "accessory_lock2", "Gate"),
        _dp(148, "accessory_lock", "Door"),
        _dp(149, "accessory_lock_state", "State"),
        _dp(150, "accessory_lock3", "Read only", mode="ro"),
        _dp(151, "accessory_lock4", "Text", kind="string"),
        {"id": "x", "code": "accessory_lock5"},
    ]

    assert list(lock_dps(schema).items()) == [
        (148, "Door"),
        (232, "Gate"),
        (300, "Lock ten"),
    ]
    assert lock_dps(json.dumps(schema)) == lock_dps(schema)
    assert lock_dps("not json") == {}


def test_dp_ids_maps_codes_to_ids() -> None:
    schema = [_dp(110, "sd_status", "", "ro", "value"), {"id": "x", "code": "bad"}]

    assert dp_ids(schema) == {"sd_status": 110}
    assert dp_ids(json.dumps(schema)) == dp_ids(schema)
    assert dp_ids(None) == {}


async def test_config_flow_uses_otp_and_finds_hidden_lock_dps(
    hass: HomeAssistant,
) -> None:
    with (
        patch.object(SmartLifeApi, "async_send_otp", new=AsyncMock()),
        patch.object(SmartLifeApi, "async_login_otp", autospec=True) as login,
        patch.object(
            SmartLifeApi,
            "async_get_intercoms",
            new=AsyncMock(return_value={DEVICE_ID: DEVICE_SCHEMA_STRING}),
        ),
    ):
        login.side_effect = _login
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": "user@example.com", "country_code": "380"},
        )
        assert result["step_id"] == "otp"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"otp": "123456"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Intercom"
    assert result["data"] == {
        "email": "user@example.com",
        CONF_COUNTRY_CODE: "380",
        CONF_SID: "session",
        CONF_ECODE: "ecode",
        CONF_PARTNER_IDENTITY: "partner",
        CONF_ENDPOINT: "https://a1.tuyaeu.com/api.json",
        CONF_DEVICE_ID: DEVICE_ID,
        CONF_DEVICE_NAME: "Intercom",
    }


async def test_reconfigure_adds_camera_auth_fields(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            "email": "user@example.com",
            CONF_COUNTRY_CODE: "380",
            CONF_SID: "old-session",
            CONF_ENDPOINT: "https://a1.tuyaeu.com/api.json",
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    entry.add_to_hass(hass)
    with (
        patch.object(SmartLifeApi, "async_send_otp", new=AsyncMock()),
        patch.object(SmartLifeApi, "async_login_otp", autospec=True) as login,
        patch.object(
            SmartLifeApi,
            "async_get_device",
            new=AsyncMock(return_value=DEVICE_SCHEMA_STRING),
        ),
    ):
        login.side_effect = _login
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "reconfigure", "entry_id": entry.entry_id},
        )
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": "user@example.com", "country_code": "380"},
        )
        assert result["step_id"] == "otp"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"otp": "123456"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert entry.data[CONF_SID] == "session"
    assert entry.data[CONF_ECODE] == "ecode"
    assert entry.data[CONF_PARTNER_IDENTITY] == "partner"


async def test_duplicate_add_refreshes_existing_entry(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            "email": "user@example.com",
            CONF_COUNTRY_CODE: "380",
            CONF_SID: "old-session",
            CONF_ENDPOINT: "https://old.tuyaeu.com/api.json",
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    entry.add_to_hass(hass)
    with (
        patch.object(SmartLifeApi, "async_send_otp", new=AsyncMock()),
        patch.object(SmartLifeApi, "async_login_otp", autospec=True) as login,
        patch.object(
            SmartLifeApi,
            "async_get_intercoms",
            new=AsyncMock(return_value={DEVICE_ID: DEVICE_SCHEMA_STRING}),
        ),
    ):
        login.side_effect = _login
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"email": "user@example.com", "country_code": "380"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"otp": "123456"}
        )

    assert result["type"] is FlowResultType.ABORT
    assert entry.data[CONF_SID] == "session"
    assert entry.data[CONF_ECODE] == "ecode"
    assert entry.data[CONF_PARTNER_IDENTITY] == "partner"


async def _login(api: SmartLifeApi, code: str) -> tuple[str, str]:
    assert code == "123456"
    api.sid = "session"
    api.ecode = "ecode"
    api.partner_identity = "partner"
    return api.sid, api.endpoint


async def test_buttons_publish_only_the_pressed_lock_dp(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            "email": "user@example.com",
            CONF_COUNTRY_CODE: "380",
            CONF_SID: "session",
            CONF_ENDPOINT: "https://a1.tuyaeu.com/api.json",
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    entry.add_to_hass(hass)
    publish = AsyncMock(return_value=True)
    with (
        patch.object(
            SmartLifeApi,
            "async_get_device",
            new=AsyncMock(return_value=DEVICE),
        ),
        patch.object(SmartLifeApi, "async_publish_dp", new=publish),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.intercom_open_door"},
            blocking=True,
        )
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.intercom_open_gate"},
            blocking=True,
        )

    assert [call.args[1:] for call in publish.await_args_list] == [
        (LOCK_DOOR, True),
        (LOCK_GATE, True),
    ]


async def test_button_surfaces_cloud_failure(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            "email": "user@example.com",
            CONF_COUNTRY_CODE: "380",
            CONF_SID: "session",
            CONF_ENDPOINT: "https://a1.tuyaeu.com/api.json",
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    entry.add_to_hass(hass)
    with (
        patch.object(
            SmartLifeApi,
            "async_get_device",
            new=AsyncMock(return_value=DEVICE),
        ),
        patch.object(
            SmartLifeApi,
            "async_publish_dp",
            new=AsyncMock(side_effect=SmartLifeError("cloud rejected command", "500")),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "button",
                "press",
                {"entity_id": "button.intercom_open_door"},
                blocking=True,
            )


async def test_api_reads_dp_log() -> None:
    api = SmartLifeApi(AsyncMock(), "user@example.com", "380", sid="session")
    api._async_request = AsyncMock(
        return_value={
            "dps": [
                {"dpId": 148, "timeStamp": 1797534505, "value": "false"},
                {"dpId": 232, "timeStr": "no time"},
            ]
        }
    )

    assert await GET_DP_LOG(api, DEVICE_ID, {232, 148}) == [(148, 1797534505)]
    api._async_request.assert_awaited_once_with(
        "tuya.m.smart.operate.all.log",
        {
            "devId": DEVICE_ID,
            "dpIds": "148,232",
            "offset": 0,
            "limit": 20,
            "startTime": "",
            "endTime": "",
            "sortType": "DESC",
        },
    )


def _lock_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            "email": "user@example.com",
            CONF_COUNTRY_CODE: "380",
            CONF_SID: "session",
            CONF_ENDPOINT: "https://a1.tuyaeu.com/api.json",
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    entry.add_to_hass(hass)
    return entry


async def _press_door(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.intercom_open_door"}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_press_acknowledged_by_the_monitor(
    hass: HomeAssistant, dp_log: AsyncMock
) -> None:
    entry = _lock_entry(hass)
    with (
        patch.object(
            SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE)
        ),
        patch.object(SmartLifeApi, "async_publish_dp", new=AsyncMock()),
        patch.object(coordinator_module, "ACK_POLL_SECONDS", 0),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        reported = int(time.time()) + 1
        # The gate report is someone else's; the door one answers the press
        dp_log.return_value = [(LOCK_DOOR, reported), (LOCK_GATE, reported)]
        await _press_door(hass)

    door = hass.states.get("event.intercom_door")
    assert door.attributes["event_type"] == "received"
    assert (
        door.attributes["reported_at"]
        == datetime.fromtimestamp(reported, UTC).isoformat()
    )
    assert door.attributes["pressed_at"] is not None
    gate = hass.states.get("event.intercom_gate")
    assert gate.attributes["event_type"] == "external"
    assert gate.attributes["pressed_at"] is None


async def test_press_the_monitor_never_reports(
    hass: HomeAssistant, dp_log: AsyncMock
) -> None:
    entry = _lock_entry(hass)
    with (
        patch.object(
            SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE)
        ),
        patch.object(SmartLifeApi, "async_publish_dp", new=AsyncMock()),
        patch.object(coordinator_module, "ACK_POLL_SECONDS", 0),
        patch.object(coordinator_module, "ACK_TIMEOUT_SECONDS", 0.05),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await _press_door(hass)

    door = hass.states.get("event.intercom_door")
    assert door.attributes["event_type"] == "not_received"
    assert door.attributes["reported_at"] is None
    assert dp_log.await_count >= 2


async def test_only_new_reports_fire(hass: HomeAssistant, dp_log: AsyncMock) -> None:
    entry = _lock_entry(hass)
    old = int(time.time()) - 60
    dp_log.return_value = [(LOCK_DOOR, old)]
    with patch.object(
        SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get("event.intercom_door").state == "unknown"

        # Opened from the monitor's screen; read at the next refresh
        new = int(time.time()) + 1
        dp_log.return_value = [(LOCK_DOOR, new), (LOCK_DOOR, old)]
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        door = hass.states.get("event.intercom_door")
        assert door.attributes["event_type"] == "external"
        fired = door.state

        # The same report again changes nothing
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get("event.intercom_door").state == fired


async def test_dp_log_failure_keeps_the_intercom_up(
    hass: HomeAssistant, dp_log: AsyncMock
) -> None:
    entry = _lock_entry(hass)
    dp_log.side_effect = SmartLifeError("request frequency limit error!")
    with patch.object(
        SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("button.intercom_open_door").state != "unavailable"
    assert hass.states.get("event.intercom_door").state == "unknown"


async def test_other_vendor_gets_numbered_lock_entities(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=OTHER_ID,
        minor_version=2,
        data={
            "email": "user@example.com",
            CONF_COUNTRY_CODE: "380",
            CONF_SID: "session",
            CONF_ENDPOINT: "https://a1.tuyaeu.com/api.json",
            CONF_DEVICE_ID: OTHER_ID,
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    entry.add_to_hass(hass)
    publish = AsyncMock(return_value=True)
    with (
        patch.object(
            SmartLifeApi, "async_get_device", new=AsyncMock(return_value=OTHER)
        ),
        patch.object(SmartLifeApi, "async_publish_dp", new=publish),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.intercom_open_lock_1"},
            blocking=True,
        )

    assert [c.args[1:] for c in publish.await_args_list] == [(150, True)]
    assert hass.states.get("button.intercom_open_lock_1").attributes[
        "friendly_name"
    ] == ("Intercom Open lock 1")
    assert hass.states.get("event.intercom_lock_1") is not None
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (device.manufacturer, device.model, device.model_id) == (
        "Tuya",
        None,
        "otherproduct0000",
    )


async def test_sd_card_entities_follow_the_monitor(hass: HomeAssistant) -> None:
    entry = _lock_entry(hass)
    get_device = AsyncMock(return_value=DEVICE_SD)
    with patch.object(SmartLifeApi, "async_get_device", new=get_device):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get("sensor.intercom_sd_card").state == "normal"
        capacity = hass.states.get("sensor.intercom_sd_card_capacity")
        assert capacity.attributes["unit_of_measurement"] == "GiB"
        assert float(capacity.state) == pytest.approx(14.82, abs=0.01)
        free = hass.states.get("sensor.intercom_sd_card_free_space")
        assert float(free.state) == pytest.approx(13.76, abs=0.01)
        # Erases the card: off until someone turns it on
        button = er.async_get(hass).async_get("button.intercom_format_sd_card")
        assert button.disabled_by is er.RegistryEntryDisabler.INTEGRATION

        get_device.return_value = {
            **DEVICE_SD,
            "dps": {**DEVICE_SD["dps"], "109": "0|0|0", "110": 5},
        }
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    assert hass.states.get("sensor.intercom_sd_card").state == "no_card"
    assert hass.states.get("sensor.intercom_sd_card_capacity").state == "unknown"


async def test_no_sd_card_entities_without_its_dps(hass: HomeAssistant) -> None:
    entry = _lock_entry(hass)
    with patch.object(
        SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.async_entity_ids("sensor") == []
    assert er.async_get(hass).async_get("button.intercom_format_sd_card") is None


async def test_format_button_publishes_only_sd_format(hass: HomeAssistant) -> None:
    entry = _lock_entry(hass)
    er.async_get(hass).async_get_or_create(
        "button",
        DOMAIN,
        f"{DEVICE_ID}_sd_format",
        config_entry=entry,
        suggested_object_id="intercom_format_sd_card",
    )
    get_device = AsyncMock(return_value=DEVICE_SD)
    publish = AsyncMock(return_value=True)
    with (
        patch.object(SmartLifeApi, "async_get_device", new=get_device),
        patch.object(SmartLifeApi, "async_publish_dp", new=publish),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        polls = get_device.await_count
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.intercom_format_sd_card"},
            blocking=True,
        )
        await hass.async_block_till_done()

        assert [c.args[1:] for c in publish.await_args_list] == [(111, True)]
        assert get_device.await_count == polls + 1

        get_device.return_value = {
            **DEVICE_SD,
            "dps": {**DEVICE_SD["dps"], "110": 5},
        }
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    assert hass.states.get("button.intercom_format_sd_card").state == "unavailable"


CHANNEL, PICTURE, MESSAGE, START, SD = (
    "ipc_c_switch_channel",
    "doorbell_pic",
    "alarm_message",
    "access_lock_support",
    "sd_status",
)


@pytest.mark.parametrize(
    ("times", "lost"),
    [
        ({}, None),
        ({CHANNEL: [1000], PICTURE: [1004], MESSAGE: [1005]}, None),
        ({CHANNEL: [1000]}, 1000),
        ({CHANNEL: [1000], MESSAGE: [900]}, 1000),
        # The newest lost ring, until a whole one or a start
        ({CHANNEL: [1000, 1500]}, 1500),
        ({CHANNEL: [1000, 1500], PICTURE: [1504]}, None),
        ({CHANNEL: [1000, 1500], START: [1500], SD: [1500]}, None),
        # Switching channels right after a start
        ({CHANNEL: [1000, 1009, 1017], START: [1000], SD: [1000]}, None),
        ({CHANNEL: [1000, 1061], START: [1000], SD: [1000]}, 1061),
        # The app asked for everything: neither a ring nor a sign of life
        ({CHANNEL: [1000], SD: [1001]}, None),
        ({CHANNEL: [1000, 1500], SD: [1500]}, 1000),
        # Its picture may still come
        ({CHANNEL: [1986]}, None),
        ({CHANNEL: [1985]}, 1985),
    ],
)
def test_lost_ring(times: dict, lost: int | None) -> None:
    assert lost_ring_at(times, 2000) == lost


async def test_frozen_after_a_lost_ring_until_the_monitor_restarts(
    hass: HomeAssistant, dp_log: AsyncMock
) -> None:
    entry = _lock_entry(hass)
    frozen = "binary_sensor.intercom_frozen"
    ring = int(time.time()) - 120
    dp_log.return_value = [(185, ring - 595), (154, ring - 596), (231, ring - 600)]

    async def refresh() -> None:
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    with patch.object(
        SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE_RINGS)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get(frozen).state == "off"
        assert dp_log.await_args.args[1:] == ({110, 148, 154, 185, 231, 232, 240}, 50)

        dp_log.return_value.insert(0, (231, ring))
        await refresh()
        state = hass.states.get(frozen)
        assert state.state == "on"
        assert state.attributes["reason"] == "ring"
        assert (
            state.attributes["since"] == datetime.fromtimestamp(ring, UTC).isoformat()
        )

        dp_log.side_effect = SmartLifeError("request frequency limit error!")
        await refresh()
        assert hass.states.get(frozen).state == "on"

        dp_log.side_effect = None
        dp_log.return_value = [
            (dp, ring + 60) for dp in (110, 231, 240)
        ] + dp_log.return_value
        await refresh()
        state = hass.states.get(frozen)
        assert state.state == "off"
        assert state.attributes["since"] is None


async def test_frozen_follows_the_video(hass: HomeAssistant, dp_log: AsyncMock) -> None:
    entry = _lock_entry(hass)
    frozen = "binary_sensor.intercom_frozen"
    ring = int(time.time()) - 60
    with patch.object(
        SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE_RINGS)
    ) as device:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        bridge = entry.runtime_data.bridge

        bridge._count_dead_session(1000)
        await hass.async_block_till_done()
        assert hass.states.get(frozen).state == "off"
        bridge._last_restart = 1000
        bridge._count_dead_session(1030)
        await hass.async_block_till_done()
        state = hass.states.get(frozen)
        assert state.state == "on"
        assert state.attributes["reason"] == "video"

        # Flowing video also clears a ring that only looked lost
        dp_log.return_value = [(231, ring)]
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(frozen).attributes["reason"] == "ring"
        bridge._on_live()
        await hass.async_block_till_done()
        assert hass.states.get(frozen).state == "off"

        # No video from an offline monitor is no freeze
        bridge._set_frozen(time.time())
        device.return_value = {**DEVICE_RINGS, "isOnline": False}
        await entry.runtime_data.async_refresh()
        device.return_value = DEVICE_RINGS
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(frozen).state == "off"


async def test_no_frozen_sensor_without_a_way_to_tell(hass: HomeAssistant) -> None:
    entry = _lock_entry(hass)
    with patch.object(
        SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE_SD)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.intercom_frozen") is None


async def test_upgrade_keeps_renamed_lock_entities(hass: HomeAssistant) -> None:
    entry = _lock_entry(hass)
    registry = er.async_get(hass)
    old = {
        f"{DEVICE_ID}_148_open_door": "button.hall_open_entrance",
        f"{DEVICE_ID}_232_open_gate": "button.hall_open_gate_unused",
        f"{DEVICE_ID}_148_door_command": "event.hall_entrance",
        f"{DEVICE_ID}_232_gate_command": "event.hall_gate_unused",
        f"{DEVICE_ID}_live": "camera.hall_live",
    }
    for unique_id, entity_id in old.items():
        domain, object_id = entity_id.split(".")
        registry.async_get_or_create(
            domain,
            DOMAIN,
            unique_id,
            config_entry=entry,
            suggested_object_id=object_id,
        )
    with patch.object(
        SmartLifeApi, "async_get_device", new=AsyncMock(return_value=DEVICE)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.minor_version == 2
    assert {
        e.unique_id: e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    } == {
        f"{DEVICE_ID}_148_open": "button.hall_open_entrance",
        f"{DEVICE_ID}_232_open": "button.hall_open_gate_unused",
        f"{DEVICE_ID}_148_command": "event.hall_entrance",
        f"{DEVICE_ID}_232_command": "event.hall_gate_unused",
        f"{DEVICE_ID}_live": "camera.hall_live",
    }
    assert hass.states.get("button.hall_open_entrance").attributes["friendly_name"] == (
        "Intercom Open door"
    )
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (device.manufacturer, device.model) == ("ABLE", "Diamond WF-FHD")


async def test_camera_entity_uses_loopback_rtsp(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            "email": "user@example.com",
            CONF_COUNTRY_CODE: "380",
            CONF_SID: "session",
            CONF_ECODE: "ecode",
            CONF_PARTNER_IDENTITY: "partner",
            CONF_ENDPOINT: "https://a1.tuyaeu.com/api.json",
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    entry.add_to_hass(hass)
    with (
        patch.object(
            SmartLifeApi,
            "async_get_device",
            new=AsyncMock(return_value=DEVICE),
        ),
        patch.object(
            CameraBridge,
            "configured",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch.object(
            CameraBridge,
            "running",
            new_callable=PropertyMock,
            return_value=True,
        ),
        patch.object(CameraBridge, "async_start", new=AsyncMock(return_value=True)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("camera.intercom_live") is not None
    assert entry.runtime_data.bridge.stream_source == (
        f"rtsp://127.0.0.1:{CAMERA_PORT}/Intercom?rtsp_transport=tcp"
    )


async def test_camera_bridge_opens_internal_rtsp_proxy(
    hass: HomeAssistant,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            "email": "user@example.com",
            CONF_COUNTRY_CODE: "380",
            CONF_SID: "session",
            CONF_ECODE: "ecode",
            CONF_PARTNER_IDENTITY: "partner",
            CONF_ENDPOINT: "https://a1.tuyaeu.com/api.json",
            CONF_DEVICE_ID: DEVICE_ID,
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    bridge = CameraBridge(hass, entry)
    server = AsyncMock()
    with patch(
        "custom_components.smartlife_intercom.bridge.asyncio.start_server",
        new=AsyncMock(return_value=server),
    ) as start_server:
        await bridge._async_start_proxy()

    assert start_server.await_args_list == [
        call(bridge._async_proxy_connection, "127.0.0.1", CAMERA_PORT),
        call(bridge._async_proxy_connection, CAMERA_PROXY_HOST, CAMERA_PROXY_PORT),
    ]
    assert bridge._proxy_servers == [server, server]
    assert CAMERA_BRIDGE_PORT not in (CAMERA_PORT, CAMERA_PROXY_PORT)


BRIDGE_BUILD = b"\x7fELF bridge build"


class FakeDownload:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aenter__(self) -> "FakeDownload":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    async def read(self) -> bytes:
        return self.data


def download_bridge(hass: HomeAssistant, tmp_path, served: bytes):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={
            CONF_SID: "session",
            CONF_ECODE: "ecode",
            CONF_PARTNER_IDENTITY: "partner",
            CONF_DEVICE_NAME: "Intercom",
        },
    )
    bridge = CameraBridge(hass, entry)
    bridge._arch = "arm64"
    binary = tmp_path / "bin" / "avent-webrtc-bridge-smartlife-v1-linux-arm64"
    session = MagicMock()
    session.get.return_value = FakeDownload(served)
    patches = (
        patch.object(
            CameraBridge, "binary", new_callable=PropertyMock, return_value=binary
        ),
        patch.object(bridge_module, "async_get_clientsession", return_value=session),
        patch.dict(BRIDGE_SHA256, {"arm64": hashlib.sha256(BRIDGE_BUILD).hexdigest()}),
    )
    return bridge, binary, session, patches


async def test_bridge_downloads_the_pinned_build_once(
    hass: HomeAssistant, tmp_path
) -> None:
    bridge, binary, session, patches = download_bridge(hass, tmp_path, BRIDGE_BUILD)
    stale = binary.with_name("avent-webrtc-bridge-linux-amd64")
    stale.parent.mkdir()
    stale.write_bytes(b"old build")
    with patches[0], patches[1], patches[2]:
        assert await bridge._async_ensure_binary()
        assert await bridge._async_ensure_binary()

    session.get.assert_called_once()
    assert session.get.call_args.args[0] == (
        "https://github.com/krasnoukhov/aventproxy/releases/download/"
        "smartlife-v1/avent-webrtc-bridge-linux-arm64"
    )
    assert binary.read_bytes() == BRIDGE_BUILD
    assert os.access(binary, os.X_OK)
    assert sorted(path.name for path in binary.parent.iterdir()) == [binary.name]


async def test_bridge_download_with_a_bad_checksum_retries_later(
    hass: HomeAssistant, tmp_path
) -> None:
    bridge, binary, _session, patches = download_bridge(hass, tmp_path, b"tampered")
    with (
        patches[0],
        patches[1],
        patches[2],
        patch.object(bridge_module, "async_call_later") as call_later,
    ):
        assert not await bridge._async_ensure_binary()
        assert not await bridge._async_ensure_binary()
        await bridge.async_stop()

    assert not binary.parent.exists()
    call_later.assert_called_once()
    call_later.return_value.assert_called_once()  # unscheduled by async_stop


@pytest.mark.parametrize(
    ("platform", "machine", "arch"),
    [
        ("linux", "x86_64", "amd64"),
        ("linux", "aarch64", "arm64"),
        ("linux", "armv7l", None),
        ("darwin", "arm64", None),
    ],
)
def test_bridge_arch_has_builds_for_linux_amd64_and_arm64(
    platform: str, machine: str, arch: str | None
) -> None:
    with (
        patch.object(bridge_module.sys, "platform", platform),
        patch.object(bridge_module.platform, "machine", return_value=machine),
    ):
        assert bridge_arch() == arch


def rtp(payload_type: int, seq: int, timestamp: int, payload: bytes) -> bytes:
    return (
        bytes([0x80, payload_type])
        + struct.pack(">HII", seq, timestamp, 0x01020304)
        + payload
    )


# The bridge's audio: 40 ms of PCM16LE per packet, timestamps step 639
PCM = struct.pack("<320h", 0, 32767, -32768, -1, *([1000] * 316))


def test_pcm_audio_becomes_mulaw() -> None:
    audio = PcmToMuLaw()
    first = audio.convert(rtp(0, 7, 223654, PCM))
    second = audio.convert(rtp(0, 8, 223654 + 639, PCM))

    assert len(first) == 12 + 320
    assert first[:4] == bytes([0x80, 0, 0, 7])
    assert struct.unpack(">I", first[4:8])[0] == 223654 // 2
    assert struct.unpack(">I", second[4:8])[0] == 223654 // 2 + 320
    assert first[8:12] == bytes([1, 2, 3, 4])
    # G.711 μ-law: silence, loudest positive, loudest negative, -1, then 1000
    assert first[12:16] == bytes([0xFF, 0x80, 0x00, 0x7E])
    assert first[16:] == bytes([0xCE]) * 316


def test_other_packets_pass_unchanged() -> None:
    audio = PcmToMuLaw()
    video = rtp(96, 1, 0, b"hevc")
    rtcp = bytes([0x80, 200]) + bytes(26)

    assert audio.convert(video) == video
    assert audio.convert(rtcp) == rtcp
    assert audio.convert(b"\x80\x00") == b"\x80\x00"


async def test_rtsp_relay_converts_only_audio() -> None:
    reply = b"RTSP/1.0 200 OK\r\nCSeq: 2\r\nContent-Length: 5\r\n\r\nv=0\r\n"
    video = rtp(96, 1, 0, b"hevc")
    audio = rtp(0, 2, 1000, PCM)
    reader = asyncio.StreamReader()
    reader.feed_data(
        reply
        + b"$\x00"
        + struct.pack(">H", len(video))
        + video
        + b"$\x02"
        + struct.pack(">H", len(audio))
        + audio
    )
    reader.feed_eof()
    writer = AsyncMock()
    writer.write = lambda data: sent.extend(data)
    sent = bytearray()

    await relay_from_bridge(reader, writer)

    converted = PcmToMuLaw().convert(audio)
    assert bytes(sent) == (
        reply
        + b"$\x00"
        + struct.pack(">H", len(video))
        + video
        + b"$\x02"
        + struct.pack(">H", len(converted))
        + converted
    )


async def test_relay_reports_rtp_packets_only() -> None:
    reply = b"RTSP/1.0 200 OK\r\nCSeq: 2\r\n\r\n"
    frames = [rtp(96, 1, 0, b"hevc"), bytes([0x80, 200]) + bytes(26), rtp(0, 2, 0, PCM)]
    reader = asyncio.StreamReader()
    reader.feed_data(
        reply + b"".join(b"$\x00" + struct.pack(">H", len(f)) + f for f in frames)
    )
    reader.feed_eof()
    writer = AsyncMock()
    writer.write = lambda data: None
    seen = []

    await relay_from_bridge(reader, writer, lambda: seen.append(1))

    assert len(seen) == 2


async def test_relay_drops_a_viewer_that_stopped_reading() -> None:
    video = rtp(96, 1, 0, b"hevc")
    reader = asyncio.StreamReader()
    reader.feed_data(b"$\x00" + struct.pack(">H", len(video)) + video)
    writer = AsyncMock()
    writer.write = lambda data: None

    async def never() -> None:
        await asyncio.Event().wait()

    writer.drain = never
    with patch("custom_components.smartlife_intercom.rtsp.CAMERA_DRAIN_SECONDS", 0.05):
        await asyncio.wait_for(relay_from_bridge(reader, writer), 1)


async def test_relay_to_bridge_reports_play() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(
        b"DESCRIBE rtsp://127.0.0.1:8556/Intercom RTSP/1.0\r\nCSeq: 1\r\n\r\n"
    )
    reader.feed_data(b"PLAY rtsp://127.0.0.1:8556/Intercom RTSP/1.0\r\nCSeq: 4\r\n\r\n")
    reader.feed_eof()
    writer = AsyncMock()
    writer.write = lambda data: None
    plays = []

    await _relay_to_bridge(reader, writer, lambda: plays.append(1))

    assert plays == [1]


def watched_bridge(hass: HomeAssistant) -> CameraBridge:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=DEVICE_ID, data={CONF_DEVICE_NAME: "Intercom"}
    )
    bridge = CameraBridge(hass, entry)
    bridge._async_stop_process = AsyncMock()
    bridge.async_start = AsyncMock(return_value=True)
    return bridge


async def test_watchdog_restarts_a_silent_stream_once_per_backoff(
    hass: HomeAssistant,
) -> None:
    bridge = watched_bridge(hass)
    with patch.object(
        CameraBridge, "running", new_callable=PropertyMock, return_value=True
    ):
        bridge._on_play()
        bridge._media_due = time.monotonic() - 1
        await bridge._async_check_media()
        assert bridge._async_stop_process.await_count == 1
        assert bridge.async_start.await_count == 1
        # A fresh start gets its time; a second silence waits out the backoff
        assert bridge._media_due > time.monotonic() + 5
        bridge._media_due = time.monotonic() - 1
        await bridge._async_check_media()
        assert bridge._async_stop_process.await_count == 1


async def test_two_dead_sessions_in_a_row_are_a_freeze(hass: HomeAssistant) -> None:
    bridge = watched_bridge(hass)
    changes = []
    bridge.on_frozen_change = lambda: changes.append(bridge.frozen_at)

    async def restart(after: float) -> None:
        """The watchdog gives up on the session, this long after the last one."""
        bridge._last_restart = time.monotonic() - after
        bridge._media_due = time.monotonic() - 1
        await bridge._async_check_media()

    with patch.object(
        CameraBridge, "running", new_callable=PropertyMock, return_value=True
    ):
        bridge._on_play()
        bridge._on_live()
        await restart(600)  # it worked until then
        await restart(31)
        assert bridge.frozen_at is None
        await restart(600)  # another single one, much later
        assert bridge.frozen_at is None
        await restart(31)
        assert bridge.frozen_at == pytest.approx(time.time(), abs=5)
        await restart(31)
        assert len(changes) == 1
        bridge._on_live()
        assert bridge.frozen_at is None
        assert len(changes) == 2


@pytest.mark.parametrize(("packets", "live"), [(22, False), (100, True)])
async def test_one_keyframe_is_no_live_video(
    hass: HomeAssistant, socket_enabled: None, packets: int, live: bool
) -> None:
    async def fake_bridge(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        packet = rtp(96, 1, 0, b"hevc")
        writer.write((b"$\x00" + struct.pack(">H", len(packet)) + packet) * packets)
        await writer.drain()
        writer.close()

    upstream = await asyncio.start_server(fake_bridge, "127.0.0.1", 0)
    bridge = watched_bridge(hass)
    proxy = await asyncio.start_server(bridge._async_proxy_connection, "127.0.0.1", 0)
    bridge._ready.set()
    with patch(
        "custom_components.smartlife_intercom.bridge.CAMERA_BRIDGE_PORT",
        upstream.sockets[0].getsockname()[1],
    ):
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", proxy.sockets[0].getsockname()[1]
        )
        writer.write(b"PLAY rtsp://127.0.0.1:8556/Intercom RTSP/1.0\r\nCSeq: 1\r\n\r\n")
        await writer.drain()
        await asyncio.wait_for(reader.read(), 2)
    assert bridge._last_media > 0
    assert bridge._session_live is live
    assert bool(bridge.live_at) is live
    writer.close()
    proxy.close()
    upstream.close()


async def test_watchdog_loop_survives_an_eager_start(hass: HomeAssistant) -> None:
    bridge = watched_bridge(hass)
    checked = asyncio.Event()
    bridge._async_check_media = AsyncMock(side_effect=checked.set)
    # As in async_start: HA runs the task's first step before the assignment
    bridge._watchdog = hass.async_create_background_task(
        bridge._async_watchdog(), "test"
    )
    await asyncio.wait_for(checked.wait(), 3)
    task, bridge._watchdog = bridge._watchdog, None
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_watchdog_leaves_a_flowing_or_unwatched_stream(
    hass: HomeAssistant,
) -> None:
    bridge = watched_bridge(hass)
    with patch.object(
        CameraBridge, "running", new_callable=PropertyMock, return_value=True
    ):
        bridge._media_due = time.monotonic() - 1
        await bridge._async_check_media()  # nobody playing
        bridge._on_play()  # the first viewer gets the start time
        await bridge._async_check_media()
        bridge._on_media()
        await bridge._async_check_media()
    bridge._async_stop_process.assert_not_awaited()


async def test_watchdog_expects_packets_at_once_from_a_reused_session(
    hass: HomeAssistant,
) -> None:
    bridge = watched_bridge(hass)
    bridge._on_play()
    bridge._on_media()
    bridge._viewers = 0  # the viewer left; the bridge keeps the session
    bridge._on_play()
    assert bridge._media_due < time.monotonic() + 5
    bridge._viewers = 0
    bridge._last_media -= 31  # past the grace: a new session gets its time
    bridge._on_play()
    assert bridge._media_due > time.monotonic() + 5


async def test_proxy_counts_the_viewer_and_drops_it_with_the_bridge(
    hass: HomeAssistant, socket_enabled: None
) -> None:
    async def fake_bridge(reader, writer):
        await reader.readuntil(b"\r\n\r\n")  # PLAY
        packet = rtp(96, 1, 0, b"hevc")
        writer.write(
            b"RTSP/1.0 200 OK\r\nCSeq: 1\r\n\r\n$\x00"
            + struct.pack(">H", len(packet))
            + packet
        )
        await writer.drain()
        await asyncio.sleep(0.2)
        writer.close()  # the bridge goes away, as on a restart

    upstream = await asyncio.start_server(fake_bridge, "127.0.0.1", 0)
    bridge = watched_bridge(hass)
    proxy = await asyncio.start_server(bridge._async_proxy_connection, "127.0.0.1", 0)
    bridge._ready.set()
    with patch(
        "custom_components.smartlife_intercom.bridge.CAMERA_BRIDGE_PORT",
        upstream.sockets[0].getsockname()[1],
    ):
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", proxy.sockets[0].getsockname()[1]
        )
        writer.write(b"PLAY rtsp://127.0.0.1:8556/Intercom RTSP/1.0\r\nCSeq: 1\r\n\r\n")
        await writer.drain()
        await reader.readuntil(b"\r\n\r\n")
        assert bridge._viewers == 1
        assert bridge._media_due > time.monotonic() + 2
        # The client sees the end at once instead of waiting on a dead stream
        assert await asyncio.wait_for(reader.read(), 2) == b"$\x00\x00\x10" + rtp(
            96, 1, 0, b"hevc"
        )
        await asyncio.sleep(0.05)
        assert bridge._viewers == 0
    writer.close()
    proxy.close()
    upstream.close()
