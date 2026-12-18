"""Fixes the bridge's audio on its way to RTSP clients.

The monitor sends 8 kHz mono PCM16LE (skill codecType 101). The bridge
announces it as PCMU/8000 but forwards the raw PCM, with timestamps counted
in bytes, so clients play loud noise. This re-encodes it as real G.711 μ-law.
"""

from __future__ import annotations

import asyncio
import sys
from array import array
from collections.abc import Callable

from .const import CAMERA_DRAIN_SECONDS

PCMU_PAYLOAD_TYPE = 0


def _mulaw(sample: int) -> int:
    """G.711 μ-law, as in the reference (Sun) encoder: 14-bit, then biased."""
    value = sample >> 2
    sign = 0x80 if value < 0 else 0
    value = min(abs(value), 8159) + 0x21
    if value > 0x1FFF:
        return 0x00 if sign else 0x80  # past the top segment: the loudest code
    exponent = max(value.bit_length() - 6, 0)
    mantissa = (value >> (exponent + 1)) & 0x0F
    return ~(sign | exponent << 4 | mantissa) & 0xFF


# Indexed by the sample as an unsigned 16-bit value
_MULAW = bytes(
    _mulaw(value - 0x10000 if value & 0x8000 else value) for value in range(0x10000)
)


class PcmToMuLaw:
    """Re-encodes one connection's PCMU-labelled PCM16LE RTP packets."""

    def __init__(self) -> None:
        self._timestamp: int | None = None

    def convert(self, packet: bytes) -> bytes:
        if (
            len(packet) < 12
            or packet[0] >> 6 != 2
            or packet[1] & 0x7F != PCMU_PAYLOAD_TYPE
        ):
            return packet
        start = 12 + 4 * (packet[0] & 0x0F)
        if packet[0] & 0x10:
            if len(packet) < start + 4:
                return packet
            start += 4 + 4 * int.from_bytes(packet[start + 2 : start + 4], "big")
        end = len(packet) - (packet[-1] if packet[0] & 0x20 else 0)
        end -= (end - start) % 2
        if end <= start:
            return packet

        samples = array("H")
        samples.frombytes(packet[start:end])
        if sys.byteorder == "big":
            samples.byteswap()

        # Counted in samples: the bridge's own timestamps run at twice the rate
        if self._timestamp is None:
            self._timestamp = int.from_bytes(packet[4:8], "big") // 2
        header = bytearray(packet[:start])
        header[0] &= 0xDF  # the padding is dropped
        header[4:8] = self._timestamp.to_bytes(4, "big")
        self._timestamp = (self._timestamp + len(samples)) & 0xFFFFFFFF
        return bytes(header) + bytes(map(_MULAW.__getitem__, samples))


async def relay_from_bridge(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    on_media: Callable[[], None] | None = None,
) -> None:
    """Relays RTSP replies as they are and interleaved RTP with fixed audio.

    Only TCP-interleaved RTP passes through here; that is what HA and the
    add-ons ask for (`rtsp_transport=tcp`). on_media is called for each RTP
    (not RTCP) packet.
    """
    audio = PcmToMuLaw()
    try:
        while True:
            marker = await reader.readexactly(1)
            if marker == b"$":
                header = await reader.readexactly(3)
                size = int.from_bytes(header[1:], "big")
                packet = await reader.readexactly(size)
                if on_media and size > 1 and not 72 <= packet[1] & 0x7F <= 76:
                    on_media()
                packet = audio.convert(packet)
                writer.write(
                    b"$" + header[:1] + len(packet).to_bytes(2, "big") + packet
                )
            else:
                head = marker + await reader.readuntil(b"\r\n\r\n")
                body = await reader.readexactly(_content_length(head))
                writer.write(head + body)
            await asyncio.wait_for(writer.drain(), CAMERA_DRAIN_SECONDS)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
        return


def _content_length(head: bytes) -> int:
    for line in head.split(b"\r\n"):
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            try:
                return max(int(value), 0)
            except ValueError:
                return 0
    return 0
