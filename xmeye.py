import hashlib
import json
import socket
import struct
from datetime import datetime

HEADER_FMT = "<BBBBIIBBHI"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 20 bytes

MSG_LOGIN = 1000
MSG_SEARCH = 1440  # OPFileQuery (1442 é OPLogQuery neste firmware)
MSG_PLAY_CLAIM = 1424  # OPPlayBack Claim
MSG_PLAY_START = 1420  # OPPlayBack DownloadStart
MSG_PLAY_DATA = 1426   # pacotes de mídia (resposta)
MSG_PLAY_CTRL = 1425   # acks / fim de stream


def _hash_password(password):
    if not password:
        return "tlJwpbo6"
    raw = hashlib.md5(password.encode()).digest()
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    return "".join(chars[(raw[i] + raw[i + 1]) % 62] for i in range(0, 16, 2))


def _pack(session_id, seq, msg_id, payload):
    if isinstance(payload, dict):
        payload = json.dumps(payload, separators=(",", ":")).encode() + b"\x0a\x00"
    header = struct.pack(
        HEADER_FMT, 0xFF, 0x00, 0x00, 0x00, session_id, seq, 0, 0, msg_id, len(payload)
    )
    return header + payload


def _recv_all(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Connection closed by camera")
        buf += chunk
    return buf


class _PictureDone(Exception):
    """Interrompe o download quando a foto chegou inteira."""


def _picture_size(buf):
    """Tamanho do JPEG no header XM 0xFE do início de ``buf``, ou None."""
    if len(buf) >= 16 and buf[:4] == b"\x00\x00\x01\xfe":
        return struct.unpack_from("<I", buf, 12)[0]
    return None


class XMEyeClient:
    def __init__(self, host, port=34567, timeout=10):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock = None
        self.session_id = 0
        self._seq = 0

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.disconnect()

    def connect(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.settimeout(self.timeout)
        self._sock.connect((self.host, self.port))

    def disconnect(self):
        """Fecha a conexão. Pode ser chamado de outra thread: o shutdown desbloqueia
        um recv em andamento (ex.: download_recording), que sai com ConnectionError/OSError.
        """
        sock = self._sock
        if not sock:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _send(self, msg_id, payload):
        self._sock.sendall(_pack(self.session_id, self._seq, msg_id, payload))
        self._seq += 1

    def _recv(self):
        raw = _recv_all(self._sock, HEADER_SIZE)
        _, _, _, _, session, _, _, _, msg_id, length = struct.unpack(HEADER_FMT, raw)
        self.session_id = session
        data = _recv_all(self._sock, length) if length else b""
        try:
            return msg_id, json.loads(data.rstrip(b"\x00\x0a"))
        except Exception:
            return msg_id, data

    def login(self, username, password):
        self._send(MSG_LOGIN, {
            "EncryptType": "MD5",
            "LoginType": "DVRIP-Web",
            "PassWord": _hash_password(password),
            "UserName": username,
        })
        _, resp = self._recv()
        return isinstance(resp, dict) and resp.get("Ret") in (100, 200)

    def _query_files(self, begin, end, channel, filetype):
        self._send(MSG_SEARCH, {
            "Name": "OPFileQuery",
            "OPFileQuery": {
                "BeginTime": begin,
                "EndTime": end,
                "Channel": channel,
                "DriverTypeMask": "0x0000FFFF",
                "Event": "*",
                "Type": filetype,
            },
        })
        _, resp = self._recv()
        if not isinstance(resp, dict):
            return []
        return list(resp.get("OPFileQuery") or [])

    def search_recordings(self, date, channel=0, filetype="h264", max_pages=50):
        """Lista todas as gravações (vídeos) do dia."""
        return self.search_files(date, filetype, channel=channel, max_pages=max_pages)

    def search_files(self, date, filetype, channel=0, max_pages=50):
        """Lista todos os arquivos do dia de um tipo: "h264" (vídeos) ou "jpg" (fotos de evento).

        A câmera limita cada OPFileQuery a ~64 resultados, então paginamos avançando
        o cursor para o EndTime do último arquivo até esgotar o dia (sem novidades).
        Fotos têm BeginTime == EndTime; a consulta a partir do cursor repete as do
        mesmo segundo, e o dedup por FileName descarta.
        """
        day_end = date.strftime("%Y-%m-%d 23:59:59")
        cursor = date.strftime("%Y-%m-%d 00:00:00")
        files = []
        seen = set()
        for _ in range(max_pages):
            batch = self._query_files(cursor, day_end, channel, filetype)
            if not batch:
                break
            new = 0
            last_end = cursor
            for f in batch:
                key = f.get("FileName") or (f.get("BeginTime"), f.get("EndTime"))
                end_t = f.get("EndTime") or f.get("BeginTime") or ""
                if end_t > last_end:
                    last_end = end_t
                if key in seen:
                    continue
                seen.add(key)
                files.append(f)
                new += 1
            # Sem progresso (nenhum arquivo novo ou cursor não avançou) = fim
            if new == 0 or last_end <= cursor or last_end >= day_end:
                break
            cursor = last_end
        files.sort(key=lambda f: f.get("BeginTime") or "")
        return files

    def download_picture(self, filename, begin, end, idle_timeout=3):
        """Baixa uma foto de evento (JPG do cartão) e devolve os bytes do JPEG, ou None.

        A foto chega pelo mesmo OPPlayBack/DownloadStart dos vídeos, como um header
        XM 0xFE de 16 bytes (tamanho do JPEG em u32 LE @ +12) seguido do JPEG. Para
        assim que o JPEG chega inteiro, sem esperar o idle-timeout de fim de arquivo.
        """
        buf = bytearray()

        def on_data(chunk):
            buf.extend(chunk)
            size = _picture_size(buf)
            if size is not None and len(buf) >= 16 + size:
                raise _PictureDone()

        try:
            self.download_recording(filename, begin, end, on_data, idle_timeout=idle_timeout)
        except _PictureDone:
            pass
        size = _picture_size(buf)
        if size is not None:
            jpeg = bytes(buf[16:16 + size])
        else:  # sem o header esperado: recorta do 1º SOI ao último EOI
            soi, eoi = buf.find(b"\xff\xd8\xff"), buf.rfind(b"\xff\xd9")
            jpeg = bytes(buf[soi:eoi + 2]) if 0 <= soi < eoi else b""
        return jpeg if jpeg.startswith(b"\xff\xd8") else None

    def download_first_iframe(self, filename, start, end, idle_timeout=4):
        """Baixa só o 1º I-frame do arquivo e devolve o Annex-B dele (VPS/SPS/PPS +
        IDR), ou None. Serve para gerar a foto dos arquivos sem foto de evento.

        Para assim que o I-frame chega inteiro (~140 KB, < 1 s), sem esperar o resto
        do arquivo nem o idle-timeout de fim.
        """
        buf = bytearray()
        found = []

        def on_data(chunk):
            buf.extend(chunk)
            frame = first_iframe(buf)
            if frame is not None:
                found.append(frame)
                raise _PictureDone()

        try:
            self.download_recording(filename, start, end, on_data, idle_timeout=idle_timeout)
        except _PictureDone:
            pass
        return found[0] if found else None

    def _recv_header(self):
        raw = _recv_all(self._sock, HEADER_SIZE)
        _, _, _, _, session, _, _, _, msg_id, length = struct.unpack(HEADER_FMT, raw)
        self.session_id = session
        return msg_id, length

    def download_recording(self, filename, start, end, on_data, idle_timeout=4):
        """Baixa um arquivo de gravação via OPPlayBack/DownloadStart.

        Os bytes brutos (com headers privados XM) são entregues em pedaços para
        ``on_data(chunk)``. Use ``demux_xm`` para extrair o stream H.264/H.265 puro.
        """
        param = {
            "PlayMode": "ByName",
            "FileName": filename,
            "StreamType": 0,
            "Value": 0,
            "TransMode": "TCP",
        }
        self._send(MSG_PLAY_CLAIM, {"Name": "OPPlayBack", "OPPlayBack": {
            "Action": "Claim", "StartTime": start, "EndTime": end, "Parameter": param}})
        _, resp = self._recv()
        if not (isinstance(resp, dict) and resp.get("Ret") in (100, 200)):
            raise RuntimeError(f"Playback claim failed: {resp}")

        self._send(MSG_PLAY_START, {"Name": "OPPlayBack", "OPPlayBack": {
            "Action": "DownloadStart", "StartTime": start, "EndTime": end, "Parameter": param}})

        self._sock.settimeout(idle_timeout)
        got_data = False
        try:
            while True:
                try:
                    msg_id, length = self._recv_header()
                except socket.timeout:
                    if got_data:
                        break  # câmera parou de enviar = fim do arquivo
                    raise
                body = _recv_all(self._sock, length) if length else b""
                if msg_id == MSG_PLAY_DATA:
                    got_data = True
                    on_data(body)
                elif msg_id == MSG_PLAY_CTRL:
                    if got_data:
                        break  # ack de fim de stream
        finally:
            try:
                self._sock.settimeout(self.timeout)
            except OSError:
                pass  # socket já fechado por disconnect() de outra thread


_XM_TYPES_VIDEO = {0xFC: (16, 12), 0xFD: (8, 4)}  # tipo -> (header_len, offset do len u32)


def parse_iframe_ts(buf, offset=0):
    """Data/hora gravada no header do I-frame XM (0xFC) que começa em ``offset``.

    Bytes 8–11 (u32 LE), resolução de 1 s. Os demais campos do header não servem:
    o byte 5 traz o fps nominal (12), mas a câmera grava a 12,5 fps reais, e os
    bytes 6–7 não são as dimensões. Devolve None se a data for inválida.
    """
    v = struct.unpack_from("<I", buf, offset + 8)[0]
    try:
        return datetime((v >> 26) + 2000, (v >> 22) & 0xF, (v >> 17) & 0x1F,
                        (v >> 12) & 0x1F, (v >> 6) & 0x3F, v & 0x3F)
    except ValueError:
        return None


def first_iframe(buf):
    """Payload (Annex-B) do primeiro I-frame XM (0xFC) completo em ``buf``, ou None.

    Procurar 00 00 01 FC direto é seguro: dentro do vídeo H.264/H.265 a sequência
    00 00 01 só aparece como start code, e 0xFC não é um header de NAL válido
    (o bit proibido está ligado).
    """
    i = buf.find(b"\x00\x00\x01\xfc")
    if i < 0 or i + 16 > len(buf):
        return None
    dlen = struct.unpack_from("<I", buf, i + 12)[0]
    if i + 16 + dlen > len(buf):
        return None
    return bytes(buf[i + 16:i + 16 + dlen])


class StreamDemux:
    """Demuxer incremental dos headers privados XM → H.264/H.265 Annex-B puro.

    Alimente pedaços com ``feed(chunk)`` conforme chegam (frames podem cruzar a
    fronteira dos chunks); retorna os bytes de vídeo já completos. Permite
    sobrepor download e transcodificação.

    Frames de vídeo: 0xFC (I, header 16B, len u32 @ +12), 0xFD (P, header 8B, len u32 @ +4).
    Áudio (0xFA) e info (0xF8/0xF9/0xFE) usam header 8B com len u16 @ +6 e são descartados.

    ``start_after`` (datetime): descarta tudo até o primeiro I-frame com horário
    >= start_after, então a saída sempre começa num I-frame. ``on_iframe(ts)`` é
    chamado para cada I-frame emitido, antes dos bytes dele. Sem argumentos, emite
    todo o vídeo (comportamento usado pelo /playback).
    """

    def __init__(self, on_iframe=None, start_after=None):
        self._buf = bytearray()
        self._on_iframe = on_iframe
        self._start_after = start_after
        self._started = start_after is None

    def feed(self, chunk):
        buf = self._buf
        buf += chunk
        out = bytearray()
        n = len(buf)
        i = 0
        while i + 8 <= n:
            if buf[i] == 0 and buf[i + 1] == 0 and buf[i + 2] == 1 and 0xF0 <= buf[i + 3] <= 0xFF:
                t = buf[i + 3]
                if t in _XM_TYPES_VIDEO:
                    hlen, off = _XM_TYPES_VIDEO[t]
                    if i + hlen > n:
                        break  # header ainda incompleto
                    dlen = struct.unpack_from("<I", buf, i + off)[0]
                    if i + hlen + dlen > n:
                        break  # payload ainda incompleto; espera mais dados
                    if t == 0xFC:
                        ts = parse_iframe_ts(buf, i)
                        if not self._started and ts is not None and ts >= self._start_after:
                            self._started = True
                        if self._started and self._on_iframe:
                            self._on_iframe(ts)
                    if self._started:
                        out += buf[i + hlen:i + hlen + dlen]
                    i += hlen + dlen
                else:  # áudio / info
                    dlen = struct.unpack_from("<H", buf, i + 6)[0]
                    if i + 8 + dlen > n:
                        break
                    i += 8 + dlen
            else:
                i += 1
        del buf[:i]  # mantém a cauda incompleta para o próximo feed
        return bytes(out)


def demux_xm(raw):
    """Versão batch do demux: processa ``raw`` inteiro de uma vez."""
    return StreamDemux().feed(raw)
