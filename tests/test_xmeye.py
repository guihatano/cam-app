import json
import socket
import threading
import time
from datetime import datetime

import pytest

import xmeye
from xmeye import StreamDemux, XMEyeClient, demux_xm, parse_iframe_ts
from xmfake import nal, pack_xm_ts, xm_audio, xm_gops, xm_iframe, xm_info, xm_pframe

T0 = datetime(2026, 12, 2, 14, 30, 0)


def test_parse_iframe_ts_real_header_from_camera():
    # Header real capturado no spike (2026-12-02 14:30:00)
    header = bytes.fromhex("000001fc530c204480e7046bb5370200")

    assert parse_iframe_ts(header, 0) == T0


@pytest.mark.parametrize("dt", [
    datetime(2026, 12, 3, 0, 0, 0),
    datetime(2026, 12, 3, 23, 59, 59),
    datetime(2031, 1, 31, 12, 34, 56),
])
def test_parse_iframe_ts_roundtrip(dt):
    frame = b"lixo" + xm_iframe(dt, nal("I"))

    assert parse_iframe_ts(frame, 4) == dt


def test_parse_iframe_ts_invalid_date_returns_none():
    frame = xm_iframe(T0, nal("I"))
    frame = frame[:8] + (0).to_bytes(4, "little") + frame[12:]  # mês 0

    assert parse_iframe_ts(frame, 0) is None


def test_pack_xm_ts_matches_real_camera_value():
    assert pack_xm_ts(T0) == 0x6B04E780


def test_default_demux_keeps_old_behavior():
    # Sem argumentos: todo vídeo (inclusive P-frames antes do 1º I) sai concatenado;
    # áudio e info são descartados. É o que o /playback usa.
    raw = (xm_pframe(nal("P-antes")) + xm_audio(b"a") + xm_iframe(T0, nal("I0"))
           + xm_info(b"i") + xm_pframe(nal("P0")))

    assert demux_xm(raw) == nal("P-antes") + nal("I0") + nal("P0")


def test_start_after_skips_earlier_gops_and_leading_p_frames():
    raw, gops = xm_gops(T0, 4, step=3)  # I-frames 14:30:00, :03, :06, :09
    raw = xm_pframe(nal("P-orfao")) + raw

    out = StreamDemux(start_after=datetime(2026, 12, 2, 14, 30, 5)).feed(raw)

    assert out == gops[2][1] + gops[3][1]


def test_start_after_equal_to_iframe_ts_starts_there():
    raw, gops = xm_gops(T0, 3, step=3)

    out = StreamDemux(start_after=datetime(2026, 12, 2, 14, 30, 3)).feed(raw)

    assert out == gops[1][1] + gops[2][1]


def test_on_iframe_receives_emitted_timestamps_in_order():
    raw, gops = xm_gops(T0, 4, step=3)
    seen = []

    StreamDemux(on_iframe=seen.append, start_after=datetime(2026, 12, 2, 14, 30, 4)).feed(raw)

    assert seen == [gops[2][0], gops[3][0]]


def test_on_iframe_without_cut_sees_every_iframe():
    raw, gops = xm_gops(T0, 3, step=3)
    seen = []

    StreamDemux(on_iframe=seen.append).feed(raw)

    assert seen == [ts for ts, _ in gops]


@pytest.mark.parametrize("start_after", [None, datetime(2026, 12, 2, 14, 30, 4)])
def test_frames_split_across_chunks(start_after):
    raw, _ = xm_gops(T0, 4, step=3)
    expected = StreamDemux(start_after=start_after).feed(raw)

    demux = StreamDemux(start_after=start_after)
    out = b"".join(demux.feed(raw[i:i + 1]) for i in range(len(raw)))  # byte a byte

    assert out == expected


def test_disconnect_from_other_thread_unblocks_recv():
    client = XMEyeClient("camera-falsa")
    ours, peer = socket.socketpair()
    client._sock = ours
    errors = []

    def reader():
        try:
            client._recv()
        except (OSError, ConnectionError) as e:
            errors.append(e)

    t = threading.Thread(target=reader)
    t.start()
    time.sleep(0.1)
    client.disconnect()
    t.join(2)

    assert not t.is_alive()
    assert errors
    client.disconnect()  # idempotente
    peer.close()


def test_disconnect_from_other_thread_interrupts_download_recording():
    client = XMEyeClient("camera-falsa")
    ours, peer = socket.socketpair()
    client._sock = ours
    # Câmera falsa aceita o claim e depois não manda nada
    peer.sendall(xmeye._pack(1, 0, xmeye.MSG_PLAY_CLAIM + 1, {"Name": "OPPlayBack", "Ret": 100}))
    errors = []

    def downloader():
        try:
            client.download_recording("/idea0/x.h264", "2026-12-02 14:30:00",
                                      "2026-12-02 14:35:00", lambda chunk: None, idle_timeout=30)
        except (OSError, ConnectionError) as e:
            errors.append(e)

    t = threading.Thread(target=downloader)
    t.start()
    time.sleep(0.2)
    client.disconnect()
    t.join(2)

    assert not t.is_alive()
    assert errors
    peer.close()


def test_pack_payload_is_json():
    # Sanidade do helper usado acima: payload JSON terminado em \n\0
    packet = xmeye._pack(1, 0, 1000, {"a": 1})
    assert json.loads(packet[20:].rstrip(b"\x00\x0a")) == {"a": 1}
