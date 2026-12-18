# Contributing

All changes target a feature branch and merge into `main` through a pull
request.

- Keep Smart Life credentials and Home Assistant config entries out of commits.
- Add or update focused tests for behavior changes; CI runs `uv run pytest`,
  ruff, hassfest and the HACS check on every pull request.
- A release is cut by bumping `version` in `manifest.json` on `main`.
- Keep the RTSP listener loopback-only.
- Never send a real Door/Gate command from automated tests.
- A bridge change is a new `smartlife-v*` tag on the fork's
  `smartlife-intercom` branch, then `BRIDGE_RELEASE` and `BRIDGE_SHA256` in
  `const.py` from its `SHA256SUMS`, and `THIRD_PARTY_NOTICES.txt`.

