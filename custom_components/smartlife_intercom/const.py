from typing import Final

DOMAIN: Final = "smartlife_intercom"
MANUFACTURER: Final = "Tuya"
# Tested products: (manufacturer, model) by Tuya product id
KNOWN_PRODUCTS: Final = {"d6m0i6jru5m3wmta": ("ABLE", "Diamond WF-FHD")}

CONF_COUNTRY_CODE: Final = "country_code"
CONF_DEVICE_ID: Final = "device_id"
CONF_DEVICE_NAME: Final = "device_name"
CONF_ENDPOINT: Final = "endpoint"
CONF_SID: Final = "sid"
CONF_ECODE: Final = "ecode"
CONF_PARTNER_IDENTITY: Final = "partner_identity"

DEFAULT_COUNTRY_CODE: Final = "380"
DEFAULT_ENDPOINT: Final = "https://a1.tuyaeu.com/api.json"
UPDATE_INTERVAL_SECONDS: Final = 60
CAMERA_PORT: Final = 8556
# The bridge binary itself; clients use CAMERA_PORT, which fixes its audio
CAMERA_BRIDGE_PORT: Final = 8558
# Watchdog: a playing stream with no packet for this long is restarted (a new
# cloud session gets CAMERA_START_SECONDS), at most once per backoff
CAMERA_STALL_SECONDS: Final = 4
CAMERA_START_SECONDS: Final = 10
# The bridge keeps a session this long after its last client leaves
CAMERA_GRACE_SECONDS: Final = 30
# The relay drops a viewer that takes no data this long; below
# CAMERA_STALL_SECONDS so the watchdog doesn't restart the camera for it
CAMERA_DRAIN_SECONDS: Final = 3
CAMERA_RESTART_BACKOFF_SECONDS: Final = 30
CAMERA_PROXY_HOST: Final = "172.30.32.1"
CAMERA_PROXY_PORT: Final = 8557
CAMERA_PHONE_DEVICE_ID: Final = "a" * 44
CAMERA_CHANNEL_KEY: Final = "071d81fa"
CAMERA_PACKAGE: Final = "com.tuya.smartlife"

# Writable bool DPs with this code prefix are entrance relays. Smart Life's
# sharing API hides them, so the official Tuya integration can't use them.
LOCK_CODE: Final = "accessory_lock"

# The monitor reports a lock DP back (false) within a second of getting a
# write, call or not; that report is the only acknowledgement. It shows up in
# Smart Life's device log ~2 s later.
ACK_POLL_SECONDS: Final = 2
ACK_TIMEOUT_SECONDS: Final = 15
# Reports this close to a press count as its acknowledgement (clock skew)
ACK_SKEW_SECONDS: Final = 2
DP_LOG_SPACING_SECONDS: Final = 1.5

EVENT_RECEIVED: Final = "received"
EVENT_NOT_RECEIVED: Final = "not_received"
EVENT_EXTERNAL: Final = "external"
