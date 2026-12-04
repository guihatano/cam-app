import pytest

import app as app_module
from app import record_type

FILES = [
    {"BeginTime": "2026-12-03 14:30:00", "EndTime": "2026-12-03 14:35:00",
     "FileName": "/idea0/2026-12-03/001/14.30.00-14.35.00[R][@3dc1][0].h264"},
    {"BeginTime": "2026-12-03 14:35:00", "EndTime": "2026-12-03 14:40:00",
     "FileName": "/idea0/2026-12-03/001/14.35.00-14.40.00[M][@3dc2][0].h264"},
    {"BeginTime": "2026-12-03 14:40:00", "EndTime": "2026-12-03 14:45:00",
     "FileName": "/idea0/2026-12-03/001/14.40.00-14.45.00[A][@3dc3][0].h264"},
]


class FakeXMEye:
    """Substitui o XMEyeClient: sem rede, devolve FILES na busca."""

    files = FILES

    def __init__(self, host, *args, **kwargs):
        self.host = host

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def login(self, user, password):
        return True

    def search_recordings(self, day, *args, **kwargs):
        return list(self.files)

    def search_files(self, day, filetype, *args, **kwargs):
        return [] if filetype == "jpg" else list(self.files)


@pytest.mark.parametrize("filename, expected", [
    ("/idea0/2026-12-03/001/14.35.00-14.40.00[R][@3dc1][0].h264", "R"),
    ("/idea0/2026-12-03/001/14.35.00-14.40.00[M][@3dc1][0].h264", "M"),
    ("/idea0/2026-12-03/001/14.35.00-14.40.00[A][@3dc1][0].h264", "A"),
    ("/idea0/2026-12-03/001/14.35.00-14.40.00[H][@3dc1][0].h264", "H"),
    ("/idea0/2026-12-03/001/sem-marcacao.h264", ""),
    ("", ""),
    (None, ""),
])
def test_record_type(filename, expected):
    assert record_type(filename) == expected


def test_api_recordings_includes_type(auth_client, monkeypatch):
    monkeypatch.setattr(app_module, "XMEyeClient", FakeXMEye)

    resp = auth_client.get("/api/recordings?date=2026-12-03")

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["date"] == "2026-12-03"
    assert [r["type"] for r in data["recordings"]] == ["R", "M", "A"]
    first = data["recordings"][0]
    assert first["start"] == "2026-12-03 14:30:00"
    assert first["end"] == "2026-12-03 14:35:00"
    assert first["filename"] == FILES[0]["FileName"]


def test_api_recordings_invalid_date(auth_client, monkeypatch):
    monkeypatch.setattr(app_module, "XMEyeClient", FakeXMEye)

    resp = auth_client.get("/api/recordings?date=xx")

    assert resp.status_code == 400


# ── /api/stream ──────────────────────────────────────────────────────────────

import subprocess  # noqa: E402
import threading  # noqa: E402
from datetime import date, datetime, timedelta  # noqa: E402

from app import resolve_start  # noqa: E402
from xmfake import xm_gops, xm_pframe, nal  # noqa: E402

FMT = "%Y-%m-%d %H:%M:%S"

STREAM_FILES = [
    {"BeginTime": "2024-05-10 14:30:00", "EndTime": "2024-05-10 14:35:00",
     "FileName": "/idea0/2024-05-10/001/14.30.00-14.35.00[R][@1][0].h264"},
    {"BeginTime": "2024-05-10 14:35:00", "EndTime": "2024-05-10 14:40:00",
     "FileName": "/idea0/2024-05-10/001/14.35.00-14.40.00[R][@2][0].h264"},
    # buraco de 10 min
    {"BeginTime": "2024-05-10 14:50:00", "EndTime": "2024-05-10 14:52:00",
     "FileName": "/idea0/2024-05-10/001/14.50.00-14.52.00[M][@3][0].h264"},
]


def recs(files=STREAM_FILES):
    return [{"start": f["BeginTime"], "end": f["EndTime"], "filename": f["FileName"],
             "type": record_type(f["FileName"])} for f in files]


@pytest.fixture(autouse=True)
def clean_stream_state():
    app_module._day_cache.clear()
    yield
    app_module._day_cache.clear()
    active = app_module._active_stream
    if active:
        active.stop()


class StreamingFake(FakeXMEye):
    """Câmera falsa: busca devolve STREAM_FILES; download emite GOPs de 3 s.

    Como a câmera real, começa um pouco antes do pedido (P-frames órfãos) e manda
    I-frames alinhados ao início do arquivo. Com ``block``, depois dos GOPs fica
    "transmitindo" até alguém chamar disconnect().
    """

    files = STREAM_FILES
    gops = 6
    block = False
    instances = []
    searches = 0

    def __init__(self, host, *args, **kwargs):
        super().__init__(host)
        self.disconnected = threading.Event()
        self.download_args = None
        StreamingFake.instances.append(self)

    def connect(self):
        pass

    def disconnect(self):
        self.disconnected.set()

    def search_recordings(self, day, *args, **kwargs):
        StreamingFake.searches += 1
        return list(self.files)

    def download_recording(self, filename, start, end, on_data, idle_timeout=4):
        self.download_args = (filename, start, end)
        f = next(f for f in self.files if f["FileName"] == filename)
        file_start = datetime.strptime(f["BeginTime"], FMT)
        cam_start = datetime.strptime(start, FMT)
        offset = (cam_start - file_start).total_seconds()
        first = file_start + timedelta(seconds=3 * -(-offset // 3))  # 1º I-frame >= cam_start
        raw, _ = xm_gops(first, self.gops, step=3)
        on_data(xm_pframe(nal("P-orfao")) + raw)
        if self.block:
            if not self.disconnected.wait(10):
                raise TimeoutError("fake: ninguém desconectou")
            raise ConnectionError("fake: desconectado")


@pytest.fixture
def fake_camera(monkeypatch):
    StreamingFake.instances = []
    StreamingFake.searches = 0
    StreamingFake.block = False
    monkeypatch.setattr(app_module, "XMEyeClient", StreamingFake)
    monkeypatch.setattr(app_module, "_remux_cmd", lambda: ["cat"])
    # conversão falsa: marca o corpo para o teste saber qual comando rodou
    monkeypatch.setattr(app_module, "_transcode_cmd", lambda: ["sh", "-c", "printf H264; exec cat"])
    return StreamingFake


@pytest.fixture
def popen_spy(monkeypatch):
    procs = []
    real = subprocess.Popen

    def spy(*args, **kwargs):
        p = real(*args, **kwargs)
        procs.append(p)
        return p

    monkeypatch.setattr(app_module.subprocess, "Popen", spy)
    return procs


def dt(hms):
    return datetime.strptime("2024-05-10 " + hms, FMT)


@pytest.mark.parametrize("hms, expected_file, expected_start", [
    ("14:32:10", 0, "14:32:10"),   # dentro do arquivo
    ("14:30:00", 0, "14:30:00"),   # borda exata do início
    ("14:35:00", 1, "14:35:00"),   # fim de um = início do próximo
    ("14:45:00", 2, "14:50:00"),   # buraco: vai para o próximo arquivo
    ("10:00:00", 0, "14:30:00"),   # antes da primeira gravação
])
def test_resolve_start(hms, expected_file, expected_start):
    rec, start = resolve_start(recs(), dt(hms))

    assert rec["filename"] == STREAM_FILES[expected_file]["FileName"]
    assert start == dt(expected_start)


def test_resolve_start_after_last_recording():
    assert resolve_start(recs(), dt("14:52:00")) is None
    assert resolve_start([], dt("14:00:00")) is None


def test_day_cache_reused_when_start_is_covered(fake_camera):
    day = date(2024, 5, 10)

    app_module._day_recordings(day, need=dt("14:31:00"))
    app_module._day_recordings(day, need=dt("14:51:00"))
    app_module._day_recordings(day)  # dia passado sem "need": cache

    assert fake_camera.searches == 1


def test_day_cache_refetches_when_start_is_past_last_end(fake_camera):
    day = date(2024, 5, 10)

    app_module._day_recordings(day, need=dt("14:31:00"))
    app_module._day_recordings(day, need=dt("14:52:30"))

    assert fake_camera.searches == 2


def test_day_cache_always_refetches_today_without_need(fake_camera):
    app_module._day_recordings(date.today())
    app_module._day_recordings(date.today())

    assert fake_camera.searches == 2


def test_stream_requires_login(client, fake_camera):
    resp = client.get("/api/stream?start=2024-05-10 14:37:00")

    assert resp.status_code == 401


@pytest.mark.parametrize("start", ["", "xx", "2024-05-10", "2024-05-10T14:37:00"])
def test_stream_invalid_start(auth_client, fake_camera, start):
    resp = auth_client.get("/api/stream", query_string={"start": start})

    assert resp.status_code == 400


def test_stream_after_last_recording_is_404(auth_client, fake_camera):
    resp = auth_client.get("/api/stream", query_string={"start": "2024-05-10 15:00:00"})

    assert resp.status_code == 404
    assert "Sem gravações" in resp.get_data(as_text=True)


def test_stream_returns_remuxed_body_from_iframe_before_start(auth_client, fake_camera, popen_spy):
    resp = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:37:00"})

    assert resp.status_code == 200
    assert resp.mimetype == "video/mp4"
    assert resp.headers["Cache-Control"] == "no-store"
    # Câmera pedida em 14:36:55 (start - 5 s); 1º I-frame >= isso é 14:36:57
    assert resp.headers["X-Stream-Start"] == "2024-05-10 14:36:57"
    assert resp.headers["X-Stream-End"] == "2024-05-10 14:40:00"
    cam = fake_camera.instances[-1]
    assert cam.download_args == (STREAM_FILES[1]["FileName"], "2024-05-10 14:36:55",
                                 "2024-05-10 14:40:00")
    _, gops = xm_gops(dt("14:36:57"), 6, step=3)
    assert resp.get_data() == b"".join(v for _, v in gops)  # sem o P-frame órfão
    assert popen_spy[0].wait(2) is not None
    assert cam.disconnected.is_set()


def test_stream_h264_body_comes_from_transcoder(auth_client, fake_camera):
    resp = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:37:00",
                                                        "codec": "h264"})

    assert resp.status_code == 200
    assert resp.headers["X-Stream-Start"] == "2024-05-10 14:36:57"
    _, gops = xm_gops(dt("14:36:57"), 6, step=3)
    assert resp.get_data() == b"H264" + b"".join(v for _, v in gops)


def test_stream_hevc_codec_is_remuxed(auth_client, fake_camera):
    resp = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:37:00",
                                                        "codec": "hevc"})

    assert resp.status_code == 200
    assert not resp.get_data().startswith(b"H264")


def test_stream_rejects_unknown_codec(auth_client, fake_camera):
    resp = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:37:00",
                                                        "codec": "vp9"})

    assert resp.status_code == 400
    assert fake_camera.instances == []


def test_transcode_cmd_matches_browser_h264_codec():
    cmd = app_module._transcode_cmd()
    remux = app_module._remux_cmd()

    assert cmd[:3] == ["nice", "-n", "10"]  # não disputa CPU com o resto do app
    assert cmd[cmd.index("-i") - 4:cmd.index("-i") + 2] == remux[remux.index("-i") - 4:remux.index("-i") + 2]
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    # o navegador abre o SourceBuffer como avc1.42E01F: baseline, nível 3.1
    assert cmd[cmd.index("-profile:v") + 1] == "baseline"
    assert cmd[cmd.index("-level:v") + 1] == "3.1"
    assert "scale=-2:720" in cmd
    assert cmd[-6:] == remux[-6:]  # mesmo MP4 fragmentado no stdout


def test_stream_camera_start_not_before_file_start(auth_client, fake_camera):
    resp = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:30:02"})

    assert resp.status_code == 200
    assert fake_camera.instances[-1].download_args[1] == "2024-05-10 14:30:00"
    assert resp.headers["X-Stream-Start"] == "2024-05-10 14:30:00"


def test_stream_in_gap_starts_next_file(auth_client, fake_camera):
    resp = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:45:00"})

    assert resp.status_code == 200
    assert resp.headers["X-Stream-Start"] == "2024-05-10 14:50:00"
    assert resp.headers["X-Stream-End"] == "2024-05-10 14:52:00"


def test_closing_response_stops_camera_and_ffmpeg(auth_client, fake_camera, popen_spy):
    fake_camera.block = True

    resp = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:37:00"},
                           buffered=False)
    first = next(iter(resp.response))
    resp.close()

    assert first.startswith(nal("I"))
    assert fake_camera.instances[-1].disconnected.is_set()
    assert popen_spy[0].poll() is not None
    assert app_module._active_stream is None


def test_new_stream_stops_previous_one(auth_client, fake_camera, popen_spy):
    fake_camera.block = True

    first = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:37:00"},
                            buffered=False)
    next(iter(first.response))
    second = auth_client.get("/api/stream", query_string={"start": "2024-05-10 14:31:00"},
                             buffered=False)
    next(iter(second.response))

    assert fake_camera.instances[-2].disconnected.is_set()
    assert popen_spy[0].poll() is not None
    assert popen_spy[1].poll() is None
    second.close()
    first.close()
    assert popen_spy[1].poll() is not None


# ── Eventos e fotos ──────────────────────────────────────────────────────────

from app import group_events  # noqa: E402


def rec(start, end, t):
    return {"start": "2024-05-10 " + start, "end": "2024-05-10 " + end,
            "filename": f"/idea0/2024-05-10/001/x[{t}].h264", "type": t}


def pic(hms):
    ts = "2024-05-10 " + hms
    return {"ts": ts, "end": ts, "filename": f"/idea1/2024-05-10/001/{hms}[M].jpg"}


def test_group_events_merges_adjacent_motion_files_and_picks_first_photo():
    recordings = [
        rec("06:00:00", "06:02:58", "R"),
        rec("06:02:58", "06:03:09", "M"),
        rec("06:03:09", "06:03:22", "M"),     # colado: mesmo evento
        rec("06:03:22", "06:05:00", "R"),
        rec("06:05:00", "06:05:20", "A"),     # separado por R: outro evento
        rec("06:05:23", "06:05:40", "M"),     # folga de 3 s: outro evento
    ]
    pictures = [pic("06:02:57"), pic("06:03:03"), pic("06:05:30")]

    events = group_events(recordings, pictures)

    assert events == [
        {"start": "2024-05-10 06:02:58", "end": "2024-05-10 06:03:22", "type": "M",
         "thumb": "2024-05-10 06:02:57"},
        {"start": "2024-05-10 06:05:00", "end": "2024-05-10 06:05:20", "type": "A",
         "thumb": None},
        {"start": "2024-05-10 06:05:23", "end": "2024-05-10 06:05:40", "type": "M",
         "thumb": "2024-05-10 06:05:30"},
    ]


def test_group_events_alarm_wins_type_when_merged():
    events = group_events([rec("06:00:00", "06:00:10", "M"), rec("06:00:10", "06:00:20", "A")], [])

    assert [(e["type"], e["end"]) for e in events] == [("A", "2024-05-10 06:00:20")]


PICTURE_FILES = [
    {"BeginTime": "2024-05-10 14:50:03", "EndTime": "2024-05-10 14:50:03",
     "FileName": "/idea1/2024-05-10/001/14.50.03-14.50.03[M][@9][0].jpg"},
]
FAKE_JPEG = b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9"


class PictureFake(StreamingFake):
    pictures = PICTURE_FILES
    downloads = 0

    def search_files(self, day, filetype, *args, **kwargs):
        return list(self.pictures) if filetype == "jpg" else list(self.files)

    def download_picture(self, filename, begin, end, idle_timeout=3):
        PictureFake.downloads += 1
        assert filename == PICTURE_FILES[0]["FileName"]
        return FAKE_JPEG


@pytest.fixture
def picture_camera(monkeypatch, tmp_path):
    PictureFake.downloads = 0
    StreamingFake.searches = 0
    monkeypatch.setattr(app_module, "XMEyeClient", PictureFake)
    monkeypatch.setattr(app_module, "THUMBS_DIR", str(tmp_path / "thumbs"))
    return tmp_path / "thumbs"


def test_api_recordings_includes_events_with_thumb(auth_client, picture_camera):
    resp = auth_client.get("/api/recordings?date=2024-05-10")

    data = resp.get_json()
    assert len(data["recordings"]) == 3
    assert data["events"] == [{"start": "2024-05-10 14:50:00", "end": "2024-05-10 14:52:00",
                               "type": "M", "thumb": "2024-05-10 14:50:03"}]


@pytest.mark.parametrize("ts", ["", "xx", "2024-05-10", "../../etc/passwd"])
def test_thumb_invalid_ts(auth_client, picture_camera, ts):
    assert auth_client.get("/api/thumb", query_string={"ts": ts}).status_code == 400


def test_thumb_unknown_photo_is_404(auth_client, picture_camera):
    resp = auth_client.get("/api/thumb", query_string={"ts": "2024-05-10 14:50:04"})

    assert resp.status_code == 404
    assert PictureFake.downloads == 0


def test_thumb_downloads_once_and_caches_on_disk(auth_client, picture_camera):
    first = auth_client.get("/api/thumb", query_string={"ts": "2024-05-10 14:50:03"})
    second = auth_client.get("/api/thumb", query_string={"ts": "2024-05-10 14:50:03"})

    assert first.status_code == 200
    assert first.mimetype == "image/jpeg"
    assert first.get_data() == FAKE_JPEG
    assert "immutable" in first.headers["Cache-Control"]
    assert second.get_data() == FAKE_JPEG
    assert PictureFake.downloads == 1
    assert (picture_camera / "2024-05-10_14-50-03.jpg").read_bytes() == FAKE_JPEG


def test_thumb_requires_login(client, picture_camera):
    assert client.get("/api/thumb", query_string={"ts": "2024-05-10 14:50:03"}).status_code == 401


# ── Foto dos cards da gravação contínua: 1º quadro do arquivo ─────────────────

class FrameFake(StreamingFake):
    downloads = 0
    iframe = nal("VPS") + nal("IDR")

    def download_first_iframe(self, filename, start, end, idle_timeout=4):
        FrameFake.downloads += 1
        assert (filename, start) == (STREAM_FILES[1]["FileName"], STREAM_FILES[1]["BeginTime"])
        return self.iframe


@pytest.fixture
def frame_camera(monkeypatch, tmp_path):
    FrameFake.downloads = 0
    FrameFake.iframe = nal("VPS") + nal("IDR")
    StreamingFake.searches = 0
    monkeypatch.setattr(app_module, "XMEyeClient", FrameFake)
    monkeypatch.setattr(app_module, "THUMBS_DIR", str(tmp_path / "thumbs"))
    # decodificação falsa: "JPEG" = SOI + o I-frame recebido no stdin
    monkeypatch.setattr(app_module, "_frame_cmd", lambda: ["sh", "-c", "printf '\\377\\330'; exec cat"])
    return tmp_path / "thumbs"


def test_frame_decodes_first_iframe_once_and_caches_on_disk(auth_client, frame_camera):
    first = auth_client.get("/api/frame", query_string={"ts": "2024-05-10 14:35:00"})
    second = auth_client.get("/api/frame", query_string={"ts": "2024-05-10 14:35:00"})

    assert first.status_code == 200
    assert first.mimetype == "image/jpeg"
    assert first.get_data() == b"\xff\xd8" + FrameFake.iframe
    assert "immutable" in first.headers["Cache-Control"]
    assert second.get_data() == first.get_data()
    assert FrameFake.downloads == 1
    # nome próprio: não colide com a foto de evento do mesmo segundo
    assert (frame_camera / "2024-05-10_14-35-00_v.jpg").exists()


def test_frame_only_for_the_start_of_a_listed_file(auth_client, frame_camera):
    resp = auth_client.get("/api/frame", query_string={"ts": "2024-05-10 14:36:00"})

    assert resp.status_code == 404
    assert FrameFake.downloads == 0


@pytest.mark.parametrize("ts", ["", "xx", "2024-05-10", "../../etc/passwd"])
def test_frame_invalid_ts(auth_client, frame_camera, ts):
    assert auth_client.get("/api/frame", query_string={"ts": ts}).status_code == 400


def test_frame_without_iframe_from_camera_is_502_and_not_cached(auth_client, frame_camera):
    FrameFake.iframe = None

    resp = auth_client.get("/api/frame", query_string={"ts": "2024-05-10 14:35:00"})

    assert resp.status_code == 502
    assert not (frame_camera / "2024-05-10_14-35-00_v.jpg").exists()


def test_frame_requires_login(client, frame_camera):
    assert client.get("/api/frame", query_string={"ts": "2024-05-10 14:35:00"}).status_code == 401


def _expire_day_cache():
    for key, (fetched, data) in list(app_module._day_cache.items()):
        app_module._day_cache[key] = (fetched - app_module.DAY_CACHE_TTL - 1, data)


def test_frame_uses_expired_day_listing_when_file_is_in_it(auth_client, frame_camera):
    # Um arquivo já listado não muda: relistar o dia (~3,5 s na câmera) a cada foto
    # depois de 10 min só deixava as fotos lentas
    auth_client.get("/api/recordings?date=2024-05-10")
    _expire_day_cache()

    resp = auth_client.get("/api/frame", query_string={"ts": "2024-05-10 14:35:00"})

    assert resp.status_code == 200
    assert StreamingFake.searches == 1


def test_thumb_uses_expired_day_listing_when_photo_is_in_it(auth_client, picture_camera):
    auth_client.get("/api/recordings?date=2024-05-10")
    _expire_day_cache()

    resp = auth_client.get("/api/thumb", query_string={"ts": "2024-05-10 14:50:03"})

    assert resp.status_code == 200
    assert StreamingFake.searches == 1


def test_frame_waits_while_a_stream_is_starting(auth_client, frame_camera):
    # Quem tocou no card quer o vídeo: a foto só usa a câmera depois que ele começou
    result = {}

    def get_frame():
        result["resp"] = auth_client.get("/api/frame", query_string={"ts": "2024-05-10 14:35:00"})

    with app_module._stream_starting():
        t = threading.Thread(target=get_frame)
        t.start()
        t.join(0.3)
        downloads_while_starting = FrameFake.downloads
    t.join(5)

    assert downloads_while_starting == 0
    assert result["resp"].status_code == 200
    assert FrameFake.downloads == 1


def test_stream_marks_itself_as_starting_until_first_frame(auth_client, fake_camera):
    seen = []
    real_begin = app_module.RecordingStream.begin

    def begin(self):
        seen.append(app_module._streams_starting)
        real_begin(self)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(app_module.RecordingStream, "begin", begin)
        resp = auth_client.get("/api/stream?start=2024-05-10 14:37:00")

    assert resp.status_code == 200
    assert seen == [1]
    assert app_module._streams_starting == 0


def _spy_timeouts(monkeypatch, fake):
    timeouts = []
    real_init = fake.__init__

    def init(self, host, *args, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        real_init(self, host)

    monkeypatch.setattr(fake, "__init__", init)
    return timeouts


def test_frame_gives_up_on_a_busy_camera_sooner(auth_client, frame_camera, monkeypatch):
    # Com um vídeo baixando, a câmera às vezes não responde à foto: 10 s presos
    # seguravam a fila inteira de fotos
    timeouts = _spy_timeouts(monkeypatch, FrameFake)

    auth_client.get("/api/frame", query_string={"ts": "2024-05-10 14:35:00"})

    assert timeouts[-1] == app_module.PHOTO_CAMERA_TIMEOUT <= 4


def test_thumb_gives_up_on_a_busy_camera_sooner(auth_client, picture_camera, monkeypatch):
    timeouts = _spy_timeouts(monkeypatch, PictureFake)

    auth_client.get("/api/thumb", query_string={"ts": "2024-05-10 14:50:03"})

    assert timeouts[-1] == app_module.PHOTO_CAMERA_TIMEOUT <= 4


def test_frame_decodes_outside_the_camera_lock(auth_client, frame_camera, monkeypatch):
    # Decodificar leva ~1 s no servidor: enquanto isso a câmera já baixa a próxima
    held = []
    real_run = subprocess.run

    def run(*args, **kwargs):
        held.append(app_module._thumb_lock.locked())
        return real_run(*args, **kwargs)

    monkeypatch.setattr(app_module.subprocess, "run", run)

    assert auth_client.get("/api/frame", query_string={"ts": "2024-05-10 14:35:00"}).status_code == 200
    assert held == [False]


def test_frame_cmd_decodes_one_hevc_frame_to_jpeg_like_camera_photos():
    cmd = app_module._frame_cmd()

    # nice 19: abaixo da conversão H.264 do PC (nice 10), que precisa de tempo real
    assert cmd[:3] == ["nice", "-n", "19"]
    assert cmd[cmd.index("-f") + 1] == "hevc"
    assert cmd[cmd.index("-frames:v") + 1] == "1"
    assert "scale=640:720" in cmd  # mesmo tamanho das fotos de evento (duas lentes)
    assert cmd[-1] == "pipe:1"


def _fake_mp4(tmp_path, monkeypatch):
    mp4 = tmp_path / "2026-12-03_14-35-00.mp4"
    mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    monkeypatch.setattr(app_module, "_prepare_playback", lambda filename, start, end: str(mp4))
    return "/playback?filename=x.h264&start=2026-12-03%2014:35:00&end=2026-12-03%2014:40:00"


def test_playback_download_is_served_as_attachment(auth_client, tmp_path, monkeypatch):
    url = _fake_mp4(tmp_path, monkeypatch)

    resp = auth_client.get(url + "&download=1")

    assert resp.status_code == 200
    assert resp.mimetype == "video/mp4"
    assert resp.headers["Content-Disposition"] == "attachment; filename=2026-12-03_14-35-00.mp4"


def test_playback_without_download_stays_inline(auth_client, tmp_path, monkeypatch):
    url = _fake_mp4(tmp_path, monkeypatch)

    resp = auth_client.get(url)

    assert resp.status_code == 200
    assert "attachment" not in resp.headers.get("Content-Disposition", "")
