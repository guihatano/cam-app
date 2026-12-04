import collections
import cv2
import hashlib
import hmac
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, date, timedelta
from urllib.parse import urlparse

from flask import (
    Flask, Response, jsonify, render_template, request, send_file, abort,
    session, redirect, url_for,
)
from dotenv import load_dotenv

from xmeye import XMEyeClient, StreamDemux
from onvif_ptz import OnvifPTZ

load_dotenv()

SECRET_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".secret_key")


def load_or_create_secret_key(path):
    """Lê a chave de sessão do arquivo; se não existir (ou estiver vazio), gera e grava com 0600.

    Mantém os logins válidos entre restarts quando SECRET_KEY não está no .env.
    """
    try:
        with open(path) as f:
            key = f.read().strip()
        if key:
            return key
    except FileNotFoundError:
        pass
    key = secrets.token_hex(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)  # o modo do os.open só vale para arquivo novo
        with os.fdopen(fd, "w") as f:
            f.write(key)
    except OSError as e:
        print(f"[auth] não foi possível gravar {path} ({e}); sessões não sobrevivem a restart")
    return key


app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or load_or_create_secret_key(SECRET_KEY_FILE)

# "Lembrar de mim": sessão permanente que expira após SESSION_DAYS sem uso. O Flask
# reemite o cookie a cada requisição (SESSION_REFRESH_EACH_REQUEST), então o prazo
# desliza. Não ligar SESSION_COOKIE_SECURE enquanto o app rodar em HTTP puro.
SESSION_DAYS = 30
app.permanent_session_lifetime = timedelta(days=SESSION_DAYS)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

RTSP_URL = os.getenv("RTSP_URL", "rtsp://admin:admin@192.168.1.100:554/")
JPEG_QUALITY = int(os.getenv("JPEG_QUALITY", "80"))
PORT = int(os.getenv("PORT", "5000"))

AUTH_USER = os.getenv("AUTH_USER", "admin")
AUTH_PASSWORD = os.getenv("AUTH_PASSWORD", "")

_parsed = urlparse(RTSP_URL)
CAMERA_HOST = _parsed.hostname
CAMERA_USER = _parsed.username or "admin"
CAMERA_PASS = _parsed.password or ""

ONVIF_PORT = int(os.getenv("ONVIF_PORT", "8899"))
PTZ_SPEED = float(os.getenv("PTZ_SPEED", "0.5"))
ptz = OnvifPTZ(CAMERA_HOST, CAMERA_USER, CAMERA_PASS, port=ONVIF_PORT)


# Stream usado no "Ao vivo" em qualidade SD. Recomendado apontar para o substream
# (resolução menor): decodificar o stream principal custa muita CPU em máquinas ARM.
LIVE_RTSP_URL = os.getenv("LIVE_RTSP_URL") or RTSP_URL
# Altura máxima do JPEG enviado ao navegador em cada qualidade. O HD usa o stream
# principal reduzido: em resolução cheia o MJPEG passaria de ~50 Mbps.
SD_MAX_HEIGHT = 720
HD_MAX_HEIGHT = 1296
# Segundos que a captura continua ativa depois que o último espectador sai
LIVE_IDLE_TIMEOUT = 10


class CameraStream:
    """Captura RTSP sob demanda: só decodifica enquanto houver alguém assistindo.

    Cada quadro é convertido para JPEG uma única vez e compartilhado entre todos
    os espectadores. A captura para LIVE_IDLE_TIMEOUT segundos após o último sair.
    """

    def __init__(self, url, max_height=None):
        self.url = url
        self.max_height = max_height
        self.cond = threading.Condition()
        self.frame = None
        self.jpeg = None
        self.seq = 0
        self.viewers = 0
        self.last_used = 0.0
        self._thread = None

    def acquire(self):
        with self.cond:
            self.viewers += 1
            self.last_used = time.monotonic()
            if self._thread is None:
                self._thread = threading.Thread(target=self._capture_loop, daemon=True)
                self._thread.start()

    def release(self):
        with self.cond:
            self.viewers -= 1
            self.last_used = time.monotonic()

    def _should_stop(self):
        return self.viewers <= 0 and time.monotonic() - self.last_used > LIVE_IDLE_TIMEOUT

    def _capture_loop(self):
        cap = None
        encode_params = [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY]
        try:
            while True:
                with self.cond:
                    if self._should_stop():
                        self._finish()
                        return

                if cap is None:
                    cap = cv2.VideoCapture(self.url)
                    if not cap.isOpened():
                        cap.release()
                        cap = None
                        time.sleep(3)
                        continue

                ret, frame = cap.read()
                if not ret:
                    cap.release()
                    cap = None
                    time.sleep(1)
                    continue

                out = frame
                h, w = frame.shape[:2]
                if self.max_height and h > self.max_height:
                    out = cv2.resize(frame, (w * self.max_height // h, self.max_height),
                                     interpolation=cv2.INTER_AREA)
                _, buffer = cv2.imencode(".jpg", out, encode_params)
                with self.cond:
                    self.frame = frame
                    self.jpeg = buffer.tobytes()
                    self.seq += 1
                    self.cond.notify_all()
        finally:
            if cap is not None:
                cap.release()
            with self.cond:
                if self._thread is threading.current_thread():  # saída por exceção
                    self._finish()

    def _finish(self):
        """Marca a captura como parada. Deve ser chamado com self.cond adquirido,
        na mesma seção crítica da decisão de parar, para acquire() nunca ver uma
        thread que já está saindo."""
        # descarta o último quadro para não servir imagem velha na próxima conexão
        self.frame = self.jpeg = None
        self._thread = None
        self.cond.notify_all()

    def wait_jpeg(self, last_seq, timeout=5):
        """Espera um JPEG mais novo que last_seq. Retorna (seq, jpeg), jpeg=None se expirar."""
        with self.cond:
            self.cond.wait_for(lambda: self.seq != last_seq and self.jpeg is not None, timeout)
            if self.seq == last_seq or self.jpeg is None:
                return last_seq, None
            return self.seq, self.jpeg

    def current_frame(self):
        """Último quadro em resolução original, ou None se a captura estiver parada."""
        with self.cond:
            return self.frame.copy() if self.frame is not None else None


LIVE_STREAMS = {
    "sd": CameraStream(LIVE_RTSP_URL, max_height=SD_MAX_HEIGHT),
    "hd": CameraStream(RTSP_URL, max_height=HD_MAX_HEIGHT),
}


def generate_mjpeg(cam):
    cam.acquire()
    try:
        seq = 0
        while True:
            seq, jpeg = cam.wait_jpeg(seq)
            if jpeg is None:
                continue
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
            )
    finally:
        # chamado quando o cliente desconecta (o servidor fecha o gerador)
        cam.release()


def capture_snapshot():
    """Quadro para o snapshot, sempre do stream principal (resolução máxima)."""
    # se alguém já assiste em HD, o quadro do stream principal está pronto
    frame = LIVE_STREAMS["hd"].current_frame()
    if frame is not None:
        return frame

    cap = cv2.VideoCapture(RTSP_URL)
    try:
        for _ in range(30):
            ret, frame = cap.read()
            if ret:
                return frame
        return None
    finally:
        cap.release()


@app.before_request
def require_login():
    if request.endpoint in ("login", "static"):
        return
    if session.get("auth"):
        return
    if request.method == "GET" and "text/html" in request.headers.get("Accept", ""):
        return redirect(url_for("login", next=request.path))
    return "Unauthorized", 401


def safe_next(nxt):
    """Só aceita caminho local ("/algo"); qualquer outra coisa volta para a index.

    Bloqueia "//host" (URL sem esquema), "\\" (navegadores tratam como "/") e
    caracteres de controle/espaço (navegadores removem tab/quebra de linha da URL,
    então "/\\t/host" vira "//host").
    """
    if (nxt.startswith("/") and not nxt.startswith("//")
            and "\\" not in nxt and not any(c.isspace() or ord(c) < 32 for c in nxt)):
        return nxt
    return url_for("index")


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        user = request.form.get("user", "")
        pw = request.form.get("password", "")
        ok_user = hmac.compare_digest(user, AUTH_USER)
        ok_pw = bool(AUTH_PASSWORD) and hmac.compare_digest(pw, AUTH_PASSWORD)
        if ok_user and ok_pw:
            session.clear()
            session["auth"] = True
            session.permanent = request.form.get("remember") == "on"
            return redirect(safe_next(request.args.get("next", "")))
        error = "Usuário ou senha inválidos."
    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/stream")
def stream():
    return Response(
        generate_mjpeg(LIVE_STREAMS.get(request.args.get("q"), LIVE_STREAMS["sd"])),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )


@app.route("/snapshot")
def snapshot():
    frame = capture_snapshot()
    if frame is None:
        return "Camera not ready", 503
    _, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
    return Response(buffer.tobytes(), mimetype="image/jpeg")


_PTZ_DIRS = {
    "up":    (0,  1), "down":  (0, -1),
    "left":  (-1, 0), "right": (1,  0),
    "upleft":   (-1,  1), "upright":   (1,  1),
    "downleft": (-1, -1), "downright": (1, -1),
}


@app.route("/ptz/move")
def ptz_move():
    direction = request.args.get("dir", "")
    if direction in _PTZ_DIRS:
        px, py = _PTZ_DIRS[direction]
        # Esta câmera tem o eixo de pan invertido em relação ao ONVIF padrão
        pan, tilt, zoom = -px * PTZ_SPEED, py * PTZ_SPEED, 0.0
    elif direction == "zoomin":
        pan, tilt, zoom = 0.0, 0.0, PTZ_SPEED
    elif direction == "zoomout":
        pan, tilt, zoom = 0.0, 0.0, -PTZ_SPEED
    else:
        return "Invalid dir", 400
    try:
        ptz.move(pan=pan, tilt=tilt, zoom=zoom)
    except Exception as e:
        return f"PTZ error: {e}", 502
    return "", 204


@app.route("/ptz/stop")
def ptz_stop():
    try:
        ptz.stop()
    except Exception as e:
        return f"PTZ error: {e}", 502
    return "", 204


_TYPE_RE = re.compile(r"\d{2}\.\d{2}\.\d{2}-\d{2}\.\d{2}\.\d{2}\[([A-Z])\]")


def record_type(filename):
    """Tipo da gravação a partir do FileName: R (regular), M (movimento), A (alarme), H (manual).

    Ex.: /idea0/2026-12-03/001/14.35.00-14.40.00[R][@3dc1][0].h264 -> "R"
    """
    m = _TYPE_RE.search(filename or "")
    return m.group(1) if m else ""


TS_FMT = "%Y-%m-%d %H:%M:%S"
# Listagem do dia em cache: o OPFileQuery paginado leva ~2 s, e cada toque na régua
# precisaria dela. Entradas valem até DAY_CACHE_TTL ou até pedirem um horário além
# do último arquivo listado (gravação nova em "hoje").
DAY_CACHE_TTL = 600
_day_cache = {}  # "YYYY-MM-DD" -> (time.monotonic() da busca, recordings)
_day_cache_lock = threading.Lock()


class CameraLoginError(Exception):
    pass


def _fetch_day(day):
    """Lista vídeos e fotos de evento do dia numa sessão só com a câmera."""
    with XMEyeClient(CAMERA_HOST) as client:
        if not client.login(CAMERA_USER, CAMERA_PASS):
            raise CameraLoginError("Camera login failed")
        files = client.search_recordings(day)
        try:
            pics = client.search_files(day, "jpg")
        except Exception as e:  # sem fotos, a timeline funciona sem miniaturas
            print(f"[recordings] não foi possível listar as fotos: {e}")
            pics = []
    recordings = []
    for f in files:
        start = f.get("StartTime") or f.get("BeginTime") or f.get("STIME", "")
        end   = f.get("EndTime")   or f.get("ETIME", "")
        name  = f.get("FileName", "")
        recordings.append({"start": start, "end": end, "filename": name,
                           "type": record_type(name)})
    pictures = [{"ts": p.get("BeginTime", ""), "end": p.get("EndTime") or p.get("BeginTime", ""),
                 "filename": p.get("FileName", "")} for p in pics]
    pictures.sort(key=lambda p: p["ts"])
    return {"recordings": recordings, "pictures": pictures}


def _day_data(day, need=None):
    """Vídeos e fotos do dia ({"recordings": [...], "pictures": [...]}), com cache em memória.

    ``need`` (datetime): horário que o chamador vai procurar; o cache serve se
    ele estiver antes do fim do último arquivo listado. Sem ``need``, hoje sempre
    reconsulta (a timeline quer ver as gravações novas) e dias passados usam o cache.
    """
    key = day.isoformat()
    with _day_cache_lock:
        entry = _day_cache.get(key)
    if entry:
        fetched, data = entry
        recordings = data["recordings"]
        if time.monotonic() - fetched < DAY_CACHE_TTL:
            if need is None and day != date.today():
                return data
            if need is not None and recordings and need < _parse_ts(recordings[-1]["end"]):
                return data
    data = _fetch_day(day)
    with _day_cache_lock:
        _day_cache[key] = (time.monotonic(), data)
    return data


def _day_recordings(day, need=None):
    """Gravações (vídeos) do dia: lista de dicts start/end/filename/type."""
    return _day_data(day, need)["recordings"]


def _find_in_day(day, need, kind, match):
    """Item da lista do dia (``kind``: "recordings" ou "pictures") que satisfaz ``match``.

    Usa a lista em cache mesmo vencida: um arquivo que já estava listado não muda, e
    relistar o dia custa ~3,5 s de câmera por foto. Só consulta a câmera se o item
    não estiver lá (ex.: arquivo novo de hoje).
    """
    with _day_cache_lock:
        entry = _day_cache.get(day.isoformat())
    if entry:
        found = next((x for x in entry[1][kind] if match(x)), None)
        if found:
            return found
    return next((x for x in _day_data(day, need)[kind] if match(x)), None)


def _parse_ts(s):
    return datetime.strptime(s, TS_FMT)


def group_events(recordings, pictures, gap=2):
    """Eventos de movimento/alarme do dia, para os cards da timeline.

    Arquivos M/A consecutivos (folga <= ``gap`` s, sem arquivo regular no meio)
    viram um evento só; tipo "A" se algum deles for alarme. ``thumb`` é o horário
    (BeginTime) da 1ª foto da câmera entre 1 s antes do início e o fim do evento,
    ou None. Lista do mais antigo para o mais recente.
    """
    events = []
    prev_was_event = False
    for r in recordings:
        if r["type"] not in ("M", "A"):
            prev_was_event = False
            continue
        try:
            start, end = _parse_ts(r["start"]), _parse_ts(r["end"])
        except ValueError:
            prev_was_event = False
            continue
        last = events[-1] if events else None
        if prev_was_event and (start - last["end"]).total_seconds() <= gap:
            last["end"] = max(last["end"], end)
            if r["type"] == "A":
                last["type"] = "A"
        else:
            events.append({"start": start, "end": end, "type": r["type"]})
        prev_was_event = True

    pics = []
    for p in pictures:
        try:
            pics.append((_parse_ts(p["ts"]), p["ts"]))
        except ValueError:
            continue
    out = []
    for ev in events:
        lo = ev["start"] - timedelta(seconds=1)
        thumb = next((ts for t, ts in pics if lo <= t <= ev["end"]), None)
        out.append({"start": ev["start"].strftime(TS_FMT), "end": ev["end"].strftime(TS_FMT),
                    "type": ev["type"], "thumb": thumb})
    return out


def resolve_start(recordings, when):
    """Arquivo onde começar a tocar ``when``: (rec, horário efetivo) ou None.

    Dentro de um arquivo, começa nele em ``when``; num buraco (ou antes da
    primeira gravação), no início do próximo; depois da última, None.
    A lista vem ordenada por início (search_recordings ordena).
    """
    for rec in recordings:
        try:
            start, end = _parse_ts(rec["start"]), _parse_ts(rec["end"])
        except ValueError:
            continue
        if when < start:
            return rec, start
        if when < end:
            return rec, when
    return None


@app.route("/api/recordings")
def api_recordings():
    date_str = request.args.get("date", date.today().isoformat())
    try:
        day = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"error": "Invalid date format"}), 400

    try:
        data = _day_data(day)
    except CameraLoginError as e:
        return jsonify({"error": str(e)}), 401
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    return jsonify({"date": date_str, "recordings": data["recordings"],
                    "events": group_events(data["recordings"], data["pictures"])})


# ── Streaming da timeline ─────────────────────────────────────────────────────
# Câmera (DVRIP) → StreamDemux → fila em memória → ffmpeg (remux -c copy) → HTTP.
# Navegador sem HEVC (PC) pede codec=h264 e o ffmpeg converte em vez de reempacotar.
# Detalhes medidos no spike C-0002 (.harn/devy/changes/C-0002-timeline-gravacoes/spike.md).

# fps real das gravações. O header XM diz 12, mas a câmera grava 12,5: com 12,
# cada arquivo de 5 min viraria 312,5 s de vídeo e o cursor da régua atrasaria.
RECORD_FPS = 12.5
# Começa até 5 s antes do horário pedido, no I-frame (GOP da câmera ~3 s)
SEEK_MARGIN = timedelta(seconds=5)
STREAM_FIRST_FRAME_TIMEOUT = 10
# A fila guarda o que a câmera mandou e o navegador ainda não consumiu. Um arquivo
# de 5 min tem ~51 MB; o limite só protege contra algo muito fora do esperado.
STREAM_QUEUE_MAX = 96 * 1024 * 1024

_active_stream = None
_active_stream_lock = threading.Lock()

# Vídeo pedido tem prioridade sobre as fotos dos cards: a câmera atende um download
# de cada vez bem (com uma foto baixando junto, o vídeo começava na metade da
# velocidade), e cada download ainda leva ~1 s para ser liberado nela.
STREAM_PRIORITY_WAIT = 10
_streams_starting = 0
_streams_cond = threading.Condition()


@contextmanager
def _stream_starting():
    """Marca um stream começando (até o 1º I-frame): as fotos esperam."""
    global _streams_starting
    with _streams_cond:
        _streams_starting += 1
    try:
        yield
    finally:
        with _streams_cond:
            _streams_starting -= 1
            _streams_cond.notify_all()


def _wait_streams_started(timeout=STREAM_PRIORITY_WAIT):
    with _streams_cond:
        _streams_cond.wait_for(lambda: _streams_starting == 0, timeout)


def _remux_cmd():
    # probesize/analyzeduration curtos: o 1º I-frame já traz VPS/SPS/PPS, não precisa
    # analisar 5 MB antes de começar. Fragmentos de 1 s (além de um por GOP) entregam
    # o 1º pedaço tocável mais cedo. Medido: 1º fragmento em 0,3 s em vez de 0,8 s.
    return [
        "ffmpeg", "-loglevel", "error",
        "-probesize", "262144", "-analyzeduration", "0",
        "-f", "hevc", "-r", str(RECORD_FPS), "-i", "pipe:0",
        "-c", "copy", "-tag:v", "hvc1",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-frag_duration", "1000000",
        "-f", "mp4", "pipe:1",
    ]


def _transcode_cmd():
    # Para navegador sem HEVC: H.264 720p (as duas lentes empilhadas, 640x720).
    # Decodificar o HEVC 2304x2592 é ~90% do custo; no servidor (8x Cortex-A53) roda
    # a ~1,6x o tempo real usando quase todos os núcleos, então o PC só toca em 1x.
    # nice: o ao vivo e a API não ficam sem CPU. Baseline 3.1 = o avc1.42E01F que o
    # navegador abre. GOP de 3 s como o da câmera: o MSE apaga o buffer antigo até o
    # próximo I-frame, e um GOP longo apagaria o que está tocando.
    return [
        "nice", "-n", "10",
        "ffmpeg", "-loglevel", "error",
        "-probesize", "262144", "-analyzeduration", "0",
        "-f", "hevc", "-r", str(RECORD_FPS), "-i", "pipe:0",
        "-vf", "scale=-2:720",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-profile:v", "baseline", "-level:v", "3.1", "-pix_fmt", "yuv420p",
        "-crf", "28", "-g", str(round(RECORD_FPS * 3)),
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-frag_duration", "1000000",
        "-f", "mp4", "pipe:1",
    ]


STREAM_CODECS = ("hevc", "h264")


class _StreamStopped(Exception):
    pass


class RecordingStream:
    """Transmite um arquivo da câmera a partir de um horário, como MP4 fragmentado
    (HEVC reempacotado, ou H.264 convertido com codec="h264").

    A câmera é lida sempre na velocidade máxima (no spike, pausar a leitura do
    socket por 15 s travou o playback), e o que o navegador ainda não consumiu fica
    numa fila em memória. O backpressure do navegador só atrasa o ffmpeg.
    """

    def __init__(self, rec, start, codec="hevc"):
        self.rec = rec
        self.start = start
        self.codec = codec
        self.first_ts = None
        self.error = None
        self.ready = threading.Event()  # 1º I-frame entregue ao ffmpeg, ou a leitura acabou
        self._client = XMEyeClient(CAMERA_HOST)
        self._proc = None
        self._queue = collections.deque()
        self._queued = 0
        self._cond = threading.Condition()
        self._reading_done = False
        self._stopped = False
        self._reader = threading.Thread(target=self._read_camera, daemon=True)
        self._writer = threading.Thread(target=self._write_ffmpeg, daemon=True)

    def begin(self):
        self._reader.start()

    def _on_iframe(self, ts):
        if self.first_ts is not None:
            return
        with self._cond:
            if self._stopped:
                raise _StreamStopped()
            self._proc = subprocess.Popen(
                _transcode_cmd() if self.codec == "h264" else _remux_cmd(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self.first_ts = ts
        self._writer.start()
        self.ready.set()

    def _push(self, data):
        with self._cond:
            if self._stopped:
                raise _StreamStopped()
            self._queue.append(data)
            self._queued += len(data)
            if self._queued > STREAM_QUEUE_MAX:
                raise RuntimeError("fila do stream passou do limite")
            self._cond.notify_all()

    def _read_camera(self):
        cut = self.start - SEEK_MARGIN
        cam_start = max(_parse_ts(self.rec["start"]), cut)
        demux = StreamDemux(on_iframe=self._on_iframe, start_after=cut)

        def on_data(chunk):
            data = demux.feed(chunk)
            if data and self.first_ts is not None:
                self._push(data)

        try:
            self._client.connect()
            if self._stopped:
                raise _StreamStopped()
            if not self._client.login(CAMERA_USER, CAMERA_PASS):
                raise CameraLoginError("Camera login failed")
            if self._stopped:
                raise _StreamStopped()
            self._client.download_recording(
                self.rec["filename"], cam_start.strftime(TS_FMT), self.rec["end"], on_data)
        except _StreamStopped:
            pass
        except Exception as e:
            if not self._stopped:
                self.error = e
                print(f"[stream] erro lendo a câmera: {e}")
        finally:
            self._client.disconnect()
            with self._cond:
                self._reading_done = True
                self._cond.notify_all()
            self.ready.set()

    def _write_ffmpeg(self):
        stdin = self._proc.stdin
        try:
            while True:
                with self._cond:
                    while not self._queue and not self._reading_done and not self._stopped:
                        self._cond.wait()
                    if self._stopped or not self._queue:
                        break  # parado, ou câmera terminou e a fila esvaziou
                    data = self._queue.popleft()
                    self._queued -= len(data)
                stdin.write(data)  # bloqueia se o navegador estiver lendo devagar
                stdin.flush()  # sem isso, até 8 KB ficam presos no buffer do Popen
        except (OSError, ValueError):
            pass  # ffmpeg morto (stop) ou stdin fechado
        finally:
            try:
                stdin.close()
            except (OSError, ValueError):
                pass

    def iter_body(self):
        stdout = self._proc.stdout
        try:
            while True:
                chunk = stdout.read1(64 * 1024)
                if not chunk:
                    break
                yield chunk
        except (OSError, ValueError):
            pass
        finally:
            self.stop()

    def stop(self):
        """Encerra tudo: conexão com a câmera, ffmpeg e threads. Idempotente."""
        global _active_stream
        with self._cond:
            if self._stopped:
                return
            self._stopped = True
            self._cond.notify_all()
            proc = self._proc
        self._client.disconnect()
        if proc:
            proc.kill()
            proc.wait()
            for f in (proc.stdin, proc.stdout):
                try:
                    f.close()
                except (OSError, ValueError):
                    pass
        current = threading.current_thread()
        for t in (self._reader, self._writer):
            if t.is_alive() and t is not current:
                t.join(2)
        with _active_stream_lock:
            if _active_stream is self:
                _active_stream = None


def _activate_stream(stream):
    """Um stream de gravação por vez: o novo encerra o anterior."""
    global _active_stream
    with _active_stream_lock:
        old, _active_stream = _active_stream, stream
    if old:
        old.stop()


@app.route("/api/stream")
def api_stream():
    try:
        start = _parse_ts(request.args.get("start", ""))
    except ValueError:
        return "start inválido", 400
    codec = request.args.get("codec", "hevc")
    if codec not in STREAM_CODECS:
        return "codec inválido", 400

    try:
        recordings = _day_recordings(start.date(), need=start)
    except CameraLoginError:
        return "Falha no login da câmera", 502
    except Exception as e:
        return f"Erro ao listar gravações: {e}", 502

    found = resolve_start(recordings, start)
    if not found:
        return "Sem gravações depois deste horário", 404
    rec, effective = found

    stream = RecordingStream(rec, effective, codec)
    with _stream_starting():
        _activate_stream(stream)
        stream.begin()
        got = stream.ready.wait(STREAM_FIRST_FRAME_TIMEOUT)
    if stream.first_ts is None:
        error = stream.error
        stream.stop()
        if not got:
            return "Câmera não respondeu", 504
        if isinstance(error, CameraLoginError):
            return "Falha no login da câmera", 502
        if error:
            return f"Erro no playback: {error}", 502
        return "A câmera não enviou vídeo para este horário", 502

    print(f"[stream] {rec['filename'].rsplit('/', 1)[-1]} a partir de {stream.first_ts} ({codec})")
    resp = Response(stream.iter_body(), mimetype="video/mp4", headers={
        "X-Stream-Start": stream.first_ts.strftime(TS_FMT),
        "X-Stream-End": rec["end"],
        "Cache-Control": "no-store",
    })
    # Garante o encerramento mesmo se o corpo nunca começar a ser lido
    resp.call_on_close(stream.stop)
    return resp


RECORDINGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recordings")
os.makedirs(RECORDINGS_DIR, exist_ok=True)
# Fotos de evento baixadas da câmera (miniaturas dos cards); pode ser apagado à vontade
THUMBS_DIR = os.path.join(RECORDINGS_DIR, "thumbs")
_thumb_lock = threading.Lock()  # um download de foto por vez na câmera
# Com um vídeo baixando, a câmera às vezes não responde à foto (medido: 1 em 5).
# Desiste antes dos 10 s padrão para não segurar as outras; o card tenta de novo depois.
PHOTO_CAMERA_TIMEOUT = 4


def _download_picture(pic):
    with XMEyeClient(CAMERA_HOST, timeout=PHOTO_CAMERA_TIMEOUT) as client:
        if not client.login(CAMERA_USER, CAMERA_PASS):
            raise CameraLoginError("Camera login failed")
        return client.download_picture(pic["filename"], pic["ts"], pic["end"])


@app.route("/api/thumb")
def api_thumb():
    """Foto de evento da câmera cujo BeginTime é ``ts``, com cache em disco.

    O arquivo é sempre resolvido pela lista de fotos da própria câmera, e o nome em
    disco vem do horário validado: o cliente nunca manda nome de arquivo.
    """
    try:
        ts = _parse_ts(request.args.get("ts", ""))
    except ValueError:
        return "ts inválido", 400

    path = os.path.join(THUMBS_DIR, ts.strftime("%Y-%m-%d_%H-%M-%S") + ".jpg")
    if not os.path.exists(path):
        key = ts.strftime(TS_FMT)
        try:
            pic = _find_in_day(ts.date(), ts, "pictures", lambda p: p["ts"] == key)
        except CameraLoginError:
            return "Falha no login da câmera", 502
        except Exception as e:
            return f"Erro ao listar fotos: {e}", 502
        if not pic:
            return "Foto não encontrada", 404
        with _thumb_lock:
            if not os.path.exists(path):
                _wait_streams_started()
                try:
                    jpeg = _download_picture(pic)
                except Exception as e:
                    return f"Erro ao baixar a foto: {e}", 502
                if not jpeg:
                    return "A câmera não enviou a foto", 502
                os.makedirs(THUMBS_DIR, exist_ok=True)
                tmp = path + ".part"
                with open(tmp, "wb") as f:
                    f.write(jpeg)
                os.replace(tmp, path)

    return _send_photo(path)


def _frame_cmd():
    # 1º quadro do arquivo (I-frame HEVC 2304x2592) -> JPEG 640x720, o mesmo formato
    # das fotos de evento da câmera (duas lentes empilhadas). Um quadro só: ~0,2 s de
    # CPU num núcleo x86, ~1 s num Cortex-A53. nice 19: abaixo da conversão H.264 do
    # PC (nice 10), que precisa acompanhar o tempo real.
    return [
        "nice", "-n", "19",
        "ffmpeg", "-loglevel", "error",
        "-f", "hevc", "-i", "pipe:0", "-frames:v", "1",
        "-vf", "scale=640:720", "-q:v", "5",
        "-f", "image2", "-c:v", "mjpeg", "pipe:1",
    ]


def _download_first_iframe(rec):
    with XMEyeClient(CAMERA_HOST, timeout=PHOTO_CAMERA_TIMEOUT) as client:
        if not client.login(CAMERA_USER, CAMERA_PASS):
            raise CameraLoginError("Camera login failed")
        return client.download_first_iframe(rec["filename"], rec["start"], rec["end"])


@app.route("/api/frame")
def api_frame():
    """Foto do arquivo de gravação que começa em ``ts``: o 1º quadro do vídeo, para
    os cards da gravação contínua (que não têm foto de evento), como no iCSee.

    Como no /api/thumb, o arquivo vem da lista da própria câmera e o nome em disco
    do horário validado. Gera uma vez (baixa só o 1º I-frame e decodifica) e guarda
    em THUMBS_DIR.
    """
    try:
        ts = _parse_ts(request.args.get("ts", ""))
    except ValueError:
        return "ts inválido", 400

    path = os.path.join(THUMBS_DIR, ts.strftime("%Y-%m-%d_%H-%M-%S") + "_v.jpg")
    if not os.path.exists(path):
        key = ts.strftime(TS_FMT)
        try:
            rec = _find_in_day(ts.date(), ts, "recordings", lambda r: r["start"] == key)
        except CameraLoginError:
            return "Falha no login da câmera", 502
        except Exception as e:
            return f"Erro ao listar gravações: {e}", 502
        if not rec:
            return "Gravação não encontrada", 404
        with _thumb_lock:  # só a câmera; decodificar fica fora, junto da próxima foto
            if os.path.exists(path):
                return _send_photo(path)
            _wait_streams_started()
            try:
                iframe = _download_first_iframe(rec)
            except Exception as e:
                return f"Erro ao baixar o vídeo: {e}", 502
        if not iframe:
            return "A câmera não enviou vídeo", 502
        try:
            jpeg = subprocess.run(_frame_cmd(), input=iframe, capture_output=True,
                                  timeout=30).stdout
        except subprocess.TimeoutExpired:
            return "Demorou demais para gerar a foto", 502
        if not jpeg.startswith(b"\xff\xd8"):
            return "Não foi possível gerar a foto", 502
        os.makedirs(THUMBS_DIR, exist_ok=True)
        tmp = f"{path}.{threading.get_ident()}.part"
        with open(tmp, "wb") as f:
            f.write(jpeg)
        os.replace(tmp, path)

    return _send_photo(path)


def _send_photo(path):
    resp = send_file(path, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "max-age=31536000, immutable"
    return resp


_playback_locks = {}
_playback_locks_guard = threading.Lock()


def _output_name(start):
    """Nome de arquivo legível derivado do horário de início: 2026-06-27_00-00-00.mp4"""
    try:
        dt = datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
        return dt.strftime("%Y-%m-%d_%H-%M-%S") + ".mp4"
    except ValueError:
        return hashlib.md5(start.encode()).hexdigest() + ".mp4"


def _prepare_playback(filename, start, end):
    """Baixa o segmento e transcoda para MP4 (H.264), baixando e convertendo em paralelo.

    Os dados da câmera são demuxados conforme chegam e enviados ao ffmpeg via pipe,
    sobrepondo download e conversão. Resultado fica cacheado em RECORDINGS_DIR.
    """
    name = _output_name(start)
    mp4_path = os.path.join(RECORDINGS_DIR, name)
    if os.path.exists(mp4_path):
        return mp4_path

    with _playback_locks_guard:
        lock = _playback_locks.setdefault(name, threading.Lock())
    with lock:
        if os.path.exists(mp4_path):
            return mp4_path

        tmp_path = mp4_path + ".part"
        err_log = tempfile.TemporaryFile()
        proc = subprocess.Popen(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-r", "12", "-i", "pipe:0",
                "-vf", "scale=-2:720",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
                "-movflags", "+faststart", "-f", "mp4",
                tmp_path,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=err_log,
        )

        demux = StreamDemux()

        def on_data(chunk):
            data = demux.feed(chunk)
            if data:
                proc.stdin.write(data)  # bloqueia se ffmpeg ficar para trás (backpressure)

        try:
            with XMEyeClient(CAMERA_HOST) as client:
                if not client.login(CAMERA_USER, CAMERA_PASS):
                    raise RuntimeError("Camera login failed")
                client.download_recording(filename, start, end, on_data)
            proc.stdin.close()
            ret = proc.wait()
        except Exception as e:
            try:
                proc.stdin.close()
            except Exception:
                pass
            proc.wait()
            err_log.seek(0)
            detail = err_log.read().decode(errors="replace")[:300]
            err_log.close()
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise RuntimeError(f"{e}; ffmpeg: {detail}".strip("; "))

        err_log.seek(0)
        detail = err_log.read().decode(errors="replace")[:300]
        err_log.close()
        if ret != 0 or not os.path.exists(tmp_path):
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise RuntimeError("ffmpeg falhou: " + detail)

        os.replace(tmp_path, mp4_path)
        return mp4_path


@app.route("/playback")
def playback():
    filename = request.args.get("filename", "")
    start    = request.args.get("start", "")
    end      = request.args.get("end", "")
    if not filename or not start or not end:
        return "Missing filename/start/end", 400

    try:
        mp4_path = _prepare_playback(filename, start, end)
    except Exception as e:
        return f"Playback error: {e}", 500

    # download=1: mesmo MP4, como anexo (botão "⬇" do player)
    if request.args.get("download") == "1":
        return send_file(mp4_path, mimetype="video/mp4", conditional=True,
                         as_attachment=True, download_name=os.path.basename(mp4_path))
    return send_file(mp4_path, mimetype="video/mp4", conditional=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, threaded=True)
