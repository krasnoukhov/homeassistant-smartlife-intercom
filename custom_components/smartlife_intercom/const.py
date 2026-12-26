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
# A frozen monitor still sends one keyframe (21 video packets, 1 audio) per
# session; a working one gets past this in ~2 s
CAMERA_LIVE_PACKETS: Final = 100
# This many sessions in a row without that is a freeze. A single one happens
# and recovers by itself.
CAMERA_DEAD_SESSIONS: Final = 2
CAMERA_DEAD_WINDOW_SECONDS: Final = 120
CAMERA_PROXY_HOST: Final = "172.30.32.1"
CAMERA_PROXY_PORT: Final = 8557
CAMERA_PHONE_DEVICE_ID: Final = "a" * 44
CAMERA_CHANNEL_KEY: Final = "071d81fa"
CAMERA_PACKAGE: Final = "com.tuya.smartlife"
# Bridge builds from krasnoukhov/aventproxy, branch smartlife-intercom
BRIDGE_RELEASE: Final = "smartlife-v1"
BRIDGE_URL: Final = (
    "https://github.com/krasnoukhov/aventproxy/releases/download/"
    "{release}/avent-webrtc-bridge-linux-{arch}"
)
BRIDGE_SHA256: Final = {
    "amd64": "496f1ab007ad09f21f74922bbadca2e937b86045584e0907898c0fffea5f143d",
    "arm64": "47bbd84845f98865f575d326d76e21f86ed30f7e54d06307bc383acd0fd7b181",
}
BRIDGE_DOWNLOAD_RETRY_SECONDS: Final = 300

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

# Tuya's standard camera SD card DPs. sd_storge (sic) is "total|used|free" in KiB.
SD_STATUS_CODE: Final = "sd_status"
SD_STORAGE_CODE: Final = "sd_storge"
SD_FORMAT_CODE: Final = "sd_format"
SD_STATUSES: Final = {
    1: "normal",
    2: "abnormal",
    3: "insufficient_space",
    4: "formatting",
    5: "no_card",
}
SD_NO_CARD: Final = 5

# A ring is a channel report, then the picture and the message ~5 s later. A
# frozen monitor sends only the first one.
RING_CHANNEL_CODE: Final = "ipc_c_switch_channel"
RING_PICTURE_CODE: Final = "doorbell_pic"
RING_MESSAGE_CODE: Final = "alarm_message"
# Reported at every start of the monitor and never otherwise
START_CODE: Final = "access_lock_support"
RING_FOLLOW_SECONDS: Final = 15
# Channels switched on the monitor's screen look like a ring; right after a
# start that is likelier than a freeze
START_SETTLE_SECONDS: Final = 60
# Enough for the newest ring and start next to the lock reports
DP_LOG_LIMIT: Final = 50

FROZEN_RING: Final = "ring"
FROZEN_VIDEO: Final = "video"

EVENT_RECEIVED: Final = "received"
EVENT_NOT_RECEIVED: Final = "not_received"
EVENT_EXTERNAL: Final = "external"
