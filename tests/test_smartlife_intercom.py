import os
import sys
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

from conftest import CONFIG

sys.path.insert(0, str(CONFIG))

from custom_components.smartlife_intercom.api import (
    SmartLifeApi,
    SmartLifeError,
)
from custom_components.smartlife_intercom.bridge import CameraBridge
from custom_components.smartlife_intercom.const import (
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
    LOCK_DOOR,
    LOCK_GATE,
)

DEVICE_ID = "bf00000000000000000000"
DEVICE = {
    "devId": DEVICE_ID,
    "name": "Intercom",
    "isOnline": True,
    "verSw": "V1.3.1",
    "schema": [
        {"id": 148, "code": "accessory_lock"},
        {"id": 232, "code": "accessory_lock2"},
    ],
    "dps": {"148": False, "232": False},
}
DEVICE_SCHEMA_STRING = {
    **DEVICE,
    "schema": '[{"id":148,"code":"accessory_lock"},{"id":232,"code":"accessory_lock2"}]',
}


@pytest.fixture(autouse=True)
def custom_component(hass: HomeAssistant):
    (CONFIG / "custom_components").is_dir()
    target = CONFIG / "custom_components"
    link = hass.config.path("custom_components")
    if not os.path.lexists(link):
        os.symlink(target, link)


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


async def test_config_flow_uses_otp_and_finds_hidden_lock_dps(
    hass: HomeAssistant,
) -> None:
    with (
        patch.object(
            SmartLifeApi, "async_send_otp", new=AsyncMock()
        ),
        patch.object(
            SmartLifeApi, "async_login_otp", autospec=True
        ) as login,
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
        patch.object(
            SmartLifeApi, "async_login_otp", autospec=True
        ) as login,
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
        patch.object(
            SmartLifeApi, "async_login_otp", autospec=True
        ) as login,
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
            new=AsyncMock(
                side_effect=SmartLifeError("cloud rejected command", "500")
            ),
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
        patch.object(
            CameraBridge, "async_start", new=AsyncMock(return_value=True)
        ),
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

    start_server.assert_awaited_once_with(
        bridge._async_proxy_connection,
        CAMERA_PROXY_HOST,
        CAMERA_PROXY_PORT,
    )
    assert bridge._proxy_server is server
