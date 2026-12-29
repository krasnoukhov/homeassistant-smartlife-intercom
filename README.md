# Smart Life Intercom for Home Assistant

Unofficial Home Assistant custom integration for Tuya Smart Life video
intercoms whose entrance relays are hidden from the official Tuya integration.
It finds any monitor with `accessory_lock` DPs in its private schema; it is
tested with the ABLE Diamond WF-FHD.

The official Tuya integration exposes the camera and ring events but not the
monitor's hidden entrance relays. It also cannot use the monitor's Smart Life
P2P camera stream through Home Assistant. This integration adds:

- OTP-based Smart Life login and reauthentication
- a button for each private relay DP
- event entities that say whether the monitor got each press, and catch opens
  from the monitor's screen or the Smart Life app
- a sensor that tells when the monitor froze and rings no longer arrive
- a local live camera entity using Smart Life's WebRTC/P2P path
- a Linux amd64/arm64 bridge, downloaded on first start, that exposes RTSP
  only on `127.0.0.1`
- HEVC video and PCMU audio for Home Assistant (WebRTC carries the audio;
  HLS drops it)

> [!IMPORTANT]
> This is a community project. It is not affiliated with or endorsed by Tuya,
> Smart Life, ABLE or Home Assistant; their names only say what it works with.
>
> - It signs in as the Smart Life Android app and uses that app's private,
>   undocumented API and P2P protocol. Tuya can change or block them at any
>   time, and this use may go against Smart Life's terms of service. Use it
>   at your own risk.
> - Its buttons drive real entrance relays. Find out what each one opens
>   before you press it or put it in an automation.
> - The camera runs a bridge binary built from a fork of a third-party
>   project. It is downloaded from a pinned GitHub release and checked
>   against its SHA-256 (see [Third-party software](#third-party-software)).
> - It comes with no warranty; see [LICENSE](LICENSE).

## How it works

```mermaid
flowchart LR
    U[Home Assistant user] -->|OTP + email| F[Config flow]
    F -->|mobile API login| SL[Smart Life cloud]
    SL -->|SID, ecode, partner identity| HA[SmartLifeApi]

    HA -->|poll device and DP log every 60 s| SL
    HA -->|button: one accessory_lock DP| SL
    HA -->|read DP log after a press| SL
    SL -->|cloud command| M[Intercom monitor]

    C[HA camera entity] -->|request stream| B[CameraBridge]
    B -->|download once, launch| W[Avent WebRTC bridge]
    W -->|Smart Life WebRTC/P2P signalling| SL
    SL -->|ICE/MQTT signalling| M
    M -->|HEVC + audio over data channel| W
    W -->|RTSP on 127.0.0.1:8558| P[RTSP relay: PCM16 to PCMU]
    P -->|RTSP on 127.0.0.1:8556| S[HA Stream / go2rtc]
    S -->|WebRTC or LL-HLS| U
```

### 1. Authentication and discovery

[`SmartLifeIntercomConfigFlow`](custom_components/smartlife_intercom/config_flow.py)
implements the Home Assistant config flow:

1. The user enters an email address and country calling code.
2. Smart Life sends an email OTP through
   `thing.m.user.email.code.send`.
3. The OTP is exchanged for a mobile session through
   `thing.m.user.email.code.login`.
4. The resulting `sid`, `ecode`, `partnerIdentity`, and mobile API endpoint are
   stored in the Home Assistant config entry.
5. The flow lists homes and devices, reads each product's private schema
   once, and offers the devices that have at least one relay DP (below).

No Smart Life password is stored. Reconfigure and reauthentication use the
same OTP flow.

The request signing and discovery implementation is in
[`SmartLifeApi`](custom_components/smartlife_intercom/api.py). Requests use
the Smart Life app protocol (`smart_life`, app version `3.8.5`): parameters
are sorted, `postData` is hashed, and the message is signed with HMAC-SHA256.
The app key, secrets and certificate hash in
[`api.py`](custom_components/smartlife_intercom/api.py) identify the public
Smart Life Android app, not a user, and are not ours. The same values have
been published for years, for example in
[ioBroker.tuya](https://github.com/Apollon77/ioBroker.tuya/blob/dc8d799a9f292f573ec03ed994ab96a7ff7326f8/lib/appcloud.js#L51-L54)
and
[tuya-uncover](https://github.com/blakadder/tuya-uncover/blob/6f351c4f689d1dc8207ff690e190e261997ffefa/uncover.py#L42-L43).
[tuya-sign-hacking](https://github.com/nalajcie/tuya-sign-hacking) explains
how Tuya apps build the signing key from them.

### 2. Device polling

[`SmartLifeIntercomCoordinator`](custom_components/smartlife_intercom/coordinator.py)
polls `tuya.m.device.get` every 60 seconds. The response drives entity
availability, reports the firmware version, and verifies that the lock DPs
are still present. A failed session starts Home Assistant's reauthentication
flow.

### 3. Entrance controls

Relay DPs are absent from the public device specification that the official
Tuya integration reads. [`lock_dps`](custom_components/smartlife_intercom/api.py)
takes every writable bool DP whose code is `accessory_lock` or
`accessory_lock<N>`, in code order. Each one gets a button and an event entity,
unique by DP id. The vendor's DP names `Door` and `Gate` get translated names;
any other name (often the factory Chinese one) becomes `Lock <N>`.

The ABLE Diamond WF-FHD has two:

| DP | Smart Life code | Vendor name |
| --- | --- | --- |
| `148` | `accessory_lock` | Door |
| `232` | `accessory_lock2` | Gate |

Its schema also has `ipc_doorlock_01`/`02`, string DPs named "door 1/2
unlock". Their payload format is unknown, so they're unused.

[`SmartLifeIntercomButton`](custom_components/smartlife_intercom/button.py)
publishes exactly one value with
`thing.m.device.dp.publish` v2:

```json
{
  "devId": "<intercom device id>",
  "gwId": "<intercom device id>",
  "dps": "{\"148\":true}",
  "reason": "offline_device"
}
```

The request also includes the Smart Life home `gid`. The `dps` field must be a
JSON-encoded string, not an object. Those details are significant: omitting
`gwId`, using an object for `dps`, or using the older endpoint causes
Smart Life to reject or ignore the command.

Setup, discovery, and polling never send a relay command. Only pressing a
button calls the publish path. On the tested ABLE monitor, DP 148 opens the
building entrance while an intercom call is active; DP 232 clicks a relay that
may have nothing wired to it.

### 4. Command acknowledgement

The monitor reports a lock DP back (`false`) within a second of getting a
write, with or without a call. Smart Life's device log,
`tuya.m.smart.operate.all.log`, shows that report about 2 s later. It is the
only acknowledgement there is: it means the monitor got the command, not that
a door opened (the entrance opens only during a call).

[`SmartLifeIntercomLockEvent`](custom_components/smartlife_intercom/event.py)
adds one event entity per lock DP. After a press the coordinator reads the log
every 2 s for up to 15 s:

| Event type | Meaning | Attributes |
| --- | --- | --- |
| `received` | the monitor reported the DP after this press | `pressed_at`, `reported_at` |
| `not_received` | no report within 15 s | `pressed_at` |
| `external` | a report with no press from Home Assistant: the monitor's screen or the Smart Life app | `reported_at` |

The coordinator also reads the log on its 60 s refresh, so `external` arrives
up to a minute late. Reports from before setup never fire. The log allows
about one request per second (`FREQUENCY_LIMIT_ERROR`), so log reads are
spaced 1.5 s apart, and a failed read only skips that round.

### 5. Live camera

[`SmartLifeIntercomCamera`](custom_components/smartlife_intercom/camera.py)
is a Home Assistant `Camera` entity with stream support. On the first stream
request:

1. [`CameraBridge`](custom_components/smartlife_intercom/bridge.py) starts
   the bridge executable. The first start downloads the build for the host's
   arch from the pinned
   [`krasnoukhov/aventproxy`](https://github.com/krasnoukhov/aventproxy/releases)
   release into `bin/`, checks its SHA-256 and retries every 5 minutes if
   the download fails.
2. The bridge authenticates with the saved Smart Life session and negotiates a
   WebRTC/P2P media session with the monitor.
3. The monitor reports HEVC/H.265 video and, in its codec skill, 8 kHz mono
   16-bit PCM audio (`codecType` 101).
4. The bridge accepts RTP from the camera's Smart Life data channel and
   forwards it over RTSP on `127.0.0.1:8558`.
5. [`relay_from_bridge`](custom_components/smartlife_intercom/rtsp.py)
   serves that RTSP to clients on `127.0.0.1:8556` (Home Assistant) and on the
   HA Supervisor bridge address `172.30.32.1:8557` (add-ons); neither is
   exposed on the LAN interface. The bridge announces its audio as PCMU/8000
   but forwards the raw PCM16LE with timestamps counted in bytes, which plays
   as loud noise, so the relay re-encodes each audio packet to G.711 μ-law
   and restamps it in samples. It handles TCP-interleaved RTP only, which is
   what `rtsp_transport=tcp` asks for.
6. Home Assistant's go2rtc passes the PCMU audio to WebRTC players. The Stream
   integration's LL-HLS fMP4 carries the video only: it keeps AAC or MP3
   audio, not PCMU.
7. The monitor offers only a Tuya TURN relay candidate, so media crosses the
   internet even on the same LAN. It ends every session after 600 s by
   closing the data channel; the bridge then closes its clients and they
   reconnect to a new session.
8. The monitor sometimes stops sending mid-session (anywhere from 5 s to
   several minutes in) while the WebRTC connection stays up; opening the live
   view in the Smart Life app is one trigger. The bridge doesn't notice and
   keeps serving the dead stream, even to viewers that reconnect within its
   30 s shutdown grace. A watchdog in the relay restarts the bridge process
   when a viewer that sent `PLAY` has had no RTP packet for 4 s, at most once
   per 30 s. A viewer that starts a new session gets 10 s for its first
   packet; one that joins within the grace gets 4 s, because HA's clients
   retry every ~5 s and might never stay 10 s. The relay drops its
   connections with the old process, so viewers reconnect to a new session
   right away. It also drops a viewer that takes no data for 3 s: the bridge
   writes to its clients in turn, so one stuck viewer stalls the others and
   would look like a silent camera.

The bridge also records the camera codec skill before generating SDP and
normalizes RTP payload type 95 from the camera to payload type 96 advertised
by RTSP. Without those mappings, Home Assistant receives packets but cannot
demux the HEVC stream.

The bridge starts on demand and is supervised by the integration. Its private
work directory and log are under:

```text
/config/.storage/smartlife_intercom_camera/<config entry id>/
```

### 6. SD card

When the schema has Tuya's standard camera DPs `sd_status` and `sd_storge`,
the integration adds diagnostic sensors from the 60 s poll:

| Entity | DP | Value |
| --- | --- | --- |
| SD card | `sd_status` | `normal`, `abnormal`, `insufficient_space`, `formatting`, `no_card` |
| SD card capacity, SD card free space | `sd_storge` | from its `total\|used\|free` KiB string; unknown without a card |

**Format SD card** (`sd_format`) erases the card. It is disabled by default
and unavailable while the monitor reports no card. With a 16 GB card the
ABLE reports `15538176|1113088|14425088`: 14.82 GiB total, 13.76 GiB free,
the same as the Smart Life app's storage page. Formatting is untested.

The ABLE also advertises a 720×576 sub-stream. The monitor accepts a WebRTC
offer for it but sends no media, so the camera always uses the 1080p stream.

### 7. Frozen monitor

The monitor's video can hang while it stays online. Rings then never reach
Home Assistant, and only a restart of the monitor helps. The **Frozen**
problem sensor ([`frozen.py`](custom_components/smartlife_intercom/frozen.py))
opens no video of its own; it turns on for either sign:

| `reason` | Sign | Noticed |
| --- | --- | --- |
| `ring` | the device log has a ring's channel report (`ipc_c_switch_channel`) with no picture (`doorbell_pic`) or message (`alarm_message`) after it | 15–75 s after the ring |
| `video` | two sessions in a row with fewer than 100 packets while someone watches: a frozen monitor sends one keyframe (21 packets) and stops | ~1 min |

`since` is the time of the lost ring, or when the video froze. It turns off
when the monitor starts (`access_lock_support` is reported only then), a ring
comes through whole, or live video flows.

A freeze that nobody rings or watches through stays unnoticed until the first
ring. Channels switched on the monitor's own screen look like a lost ring;
those within a minute of a start are ignored.

## Installation

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=krasnoukhov&repository=homeassistant-smartlife-intercom&category=Integration)

Click the button above, or add
`https://github.com/krasnoukhov/homeassistant-smartlife-intercom` to HACS as a
custom repository (type **Integration**). Download **Smart Life Intercom** and
restart Home Assistant. Home Assistant 2025.3 or newer is required.

Add **Smart Life Intercom**, enter the Smart Life account email and country
calling code, then complete the emailed OTP flow. Reauthentication is also
OTP-based; the integration stores no Smart Life password.

The camera bridge runs on Linux amd64 and arm64 (HA OS, supervised or
container). Elsewhere the integration sets up without the camera. The first
camera start needs access to github.com.

## Security and behavior

- The bridge RTSP listener binds only to `127.0.0.1:8558`, and the relay for
  Home Assistant only to `127.0.0.1:8556`. The add-on-facing relay binds only
  to `172.30.32.1:8557` on the Supervisor bridge; it is not exposed on the
  LAN interface.
- Smart Life SID/ecode/partner credentials remain in the HA config entry.
- Camera startup is local; Smart Life cloud/P2P is used for the media session.
- Setup and coordinator refreshes never activate either relay.
- A button press publishes exactly one DP command, for that button's relay.
- **Format SD card** is disabled by default; pressing it erases the card.
- The bridge accepts no public connection and does not expose an
  unauthenticated LAN stream.
- The monitor's Smart Life cloud/P2P service is still required; this is not a
  direct LAN integration.
- On the ABLE monitor the Door relay requires an active intercom call.

## Limitations

- The integration relies on reverse-engineered Smart Life mobile API/P2P
  behavior and can break if Tuya changes it.
- The camera bridge runs on Linux amd64 and arm64 only.
- Only an account in Tuya's EU data center is tested. Sign-in starts at
  `a1.tuyaeu.com` and then switches to the data center Smart Life returns, but
  accounts in other regions may not get that far.
- Only the ABLE Diamond WF-FHD is tested. Other monitors with
  `accessory_lock` DPs get buttons and events; the camera relay assumes the
  ABLE's HEVC video and PCM16 audio.
- Live video requires an Internet/P2P session even though the RTSP output is
  local.
- Nothing confirms that a door opened. The `received` event means the monitor
  got the command; the entrance still opens only during a call.
- On the ABLE monitor, DP 148 opens only during a call.

## Development

Tests and linting run with [uv](https://docs.astral.sh/uv/), the same way CI
runs them:

```bash
uv sync
uv run pytest
uv run ruff format
uv run ruff check
```

All code changes to `main` must go through a pull request. Do not commit config
entries, OTP values, SID/ecode data, or real device IDs.

The test suite covers OTP/configure/reconfigure flows, private-schema
discovery for any product with relay DPs, entity naming and the 1.2 unique ID
migration, exact DP request shape, button failures, press acknowledgement and
external opens from the DP log, SD card sensors and formatting, frozen monitor
detection, and loopback RTSP source selection.

## Third-party software

The WebRTC bridge is built from the
[`smartlife-intercom`](https://github.com/krasnoukhov/aventproxy/tree/smartlife-intercom)
branch of a fork of
[`thekoma/aventproxy`](https://github.com/thekoma/aventproxy), on top of
[`3563d6f`](https://github.com/thekoma/aventproxy/commit/3563d6f4b69ddbb65045ac9d34116a2c8cd83ce7).
See
[`THIRD_PARTY_NOTICES.txt`](custom_components/smartlife_intercom/THIRD_PARTY_NOTICES.txt)
for its MIT notice and changes.

## References

### Implementation

- [Home Assistant setup and unload](custom_components/smartlife_intercom/__init__.py)
- [Smart Life API client and request signing](custom_components/smartlife_intercom/api.py)
- [OTP config flow](custom_components/smartlife_intercom/config_flow.py)
- [Device coordinator](custom_components/smartlife_intercom/coordinator.py)
- [Relay button entities](custom_components/smartlife_intercom/button.py)
- [Lock command event entities](custom_components/smartlife_intercom/event.py)
- [Frozen monitor detection](custom_components/smartlife_intercom/frozen.py)
- [Camera entity](custom_components/smartlife_intercom/camera.py)
- [Bridge process lifecycle](custom_components/smartlife_intercom/bridge.py)
- [Focused tests](tests/test_smartlife_intercom.py)
- [Third-party notices](custom_components/smartlife_intercom/THIRD_PARTY_NOTICES.txt)

### Protocol and platform documentation

- [Home Assistant custom integrations](https://contributors.home-assistant.io/core/integrations/create/)
- [Home Assistant config entries](https://contributors.home-assistant.io/core/integrations/config-entries/)
- [Home Assistant camera entity](https://contributors.home-assistant.io/core/entities/camera/)
- [Home Assistant Stream integration](https://www.home-assistant.io/integrations/stream/)
- [Avent proxy project](https://github.com/thekoma/aventproxy)
- [`tuya-sign-hacking`: Tuya app request signing](https://github.com/nalajcie/tuya-sign-hacking)
- [`xtend_tuya` issue #1121: hidden lock DPs rejected by the sharing API](https://github.com/azerty9971/xtend_tuya/issues/1121)

The Smart Life mobile actions described above are private API behavior
observed from the live integration. No public Smart Life endpoint reference is
published; the implementation and tests in this repository are the executable
reference.

