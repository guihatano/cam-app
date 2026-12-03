"""Monta bytes no formato privado XM (o que a câmera manda no playback DVRIP).

Layout confirmado no spike C-0002 (ver .harn/devy/changes/C-0002-timeline-gravacoes/spike.md).
"""
import struct
from datetime import timedelta


def pack_xm_ts(dt):
    """Data/hora empacotada dos bytes 8–11 do header do I-frame."""
    return (((dt.year - 2000) << 26) | (dt.month << 22) | (dt.day << 17)
            | (dt.hour << 12) | (dt.minute << 6) | dt.second)


def xm_iframe(ts, payload):
    # Bytes 4–7 iguais aos da câmera real: 0x53, fps nominal 12, 0x20, 0x44
    return (b"\x00\x00\x01\xfc" + bytes([0x53, 12, 0x20, 0x44])
            + struct.pack("<II", pack_xm_ts(ts), len(payload)) + payload)


def xm_pframe(payload):
    return b"\x00\x00\x01\xfd" + struct.pack("<I", len(payload)) + payload


def xm_audio(payload):
    return b"\x00\x00\x01\xfa" + bytes([0x0e, 0x02]) + struct.pack("<H", len(payload)) + payload


def xm_info(payload):
    return b"\x00\x00\x01\xf9" + bytes([0x0e, 0x00]) + struct.pack("<H", len(payload)) + payload


def nal(tag):
    """Payload de vídeo falso, em Annex-B, identificável no teste."""
    return b"\x00\x00\x00\x01" + tag.encode()


def xm_gops(start, count, step=3, p_frames=2):
    """Sequência de GOPs: I-frame a cada ``step`` segundos, P-frames e áudio no meio.

    Devolve (bytes_xm, [(ts, video_annexb_do_gop), ...]).
    """
    raw = bytearray()
    gops = []
    for g in range(count):
        ts = start + timedelta(seconds=g * step)
        video = bytearray()
        payload = nal(f"I{g}")
        raw += xm_iframe(ts, payload)
        video += payload
        raw += xm_info(b"info")
        for p in range(p_frames):
            payload = nal(f"P{g}.{p}")
            raw += xm_pframe(payload)
            video += payload
            raw += xm_audio(b"aud")
        gops.append((ts, bytes(video)))
    return bytes(raw), gops
