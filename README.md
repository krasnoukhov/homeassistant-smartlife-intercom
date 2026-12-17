# Smart Life Intercom for Home Assistant

Private Home Assistant custom integration for the ABLE Diamond WF-FHD
intercom used through Tuya Smart Life.

The official Tuya integration exposes the camera and ring events but not the
monitor's hidden entrance relays. This integration adds:

- OTP-based Smart Life login and reauthentication
- `Open door` and `Open gate` button entities for the private lock DPs
- a local live camera entity using Smart Life's WebRTC/P2P path
- a bundled Linux AMD64 bridge that exposes RTSP only on `127.0.0.1`
- Home Assistant HLS output with HEVC video and PCMU audio

## Installation

Copy `custom_components/smartlife_intercom` into Home Assistant's
`/config/custom_components/` directory and restart Home Assistant.

Add **Smart Life Intercom**, enter the Smart Life account email and country
calling code, then complete the emailed OTP flow. Reauthentication is also
OTP-based; the integration stores no Smart Life password.

The bundled camera bridge is Linux AMD64 only. The integration is intended for
HA OS or supervised/container installations on x86-64 where the bridge
executable can be started.

## Security and behavior

- The RTSP listener binds only to `127.0.0.1:8556`.
- Smart Life SID/ecode/partner credentials remain in the HA config entry.
- Camera startup is local; Smart Life cloud/P2P is used for the media session.
- Setup and coordinator refreshes never activate either relay.
- A button press publishes exactly one DP command: `148` for Door or `232`
  for Gate.
- The Door relay requires an active intercom media connection in the current
  hardware setup.

The Gate output is retained for hardware testing; it may not be connected to a
physical lock.

## Development

The integration and tests are copied from the deployed Home Assistant setup.
Run the focused tests in the HA test environment:

```bash
/config/tools/ha_tests.sh test_smartlife_intercom.py
```

All code changes to `main` must go through a pull request. Do not commit config
entries, OTP values, SID/ecode data, or real device IDs.

## Third-party software

The bundled WebRTC bridge is derived from `thekoma/aventproxy` at commit
`3563d6f4b69ddbb65045ac9d34116a2c8cd83ce7`. See
`custom_components/smartlife_intercom/THIRD_PARTY_NOTICES.txt`.

