#!/usr/bin/env python3
"""Spike C-0002: mede como o firmware da câmera responde ao playback DVRIP.

Só leitura: faz login, busca e reproduz gravações; não altera nada na câmera.
Credenciais vêm do RTSP_URL do .env e nunca são impressas.

Uso:
    venv/bin/python .harn/devy/changes/C-0002-timeline-gravacoes/spike/spike_playback.py \
        --out /tmp/c0002-spike [--date 2026-12-02] [--skip-pause]
"""
import argparse
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import xmeye  # noqa: E402

FMT = "%Y-%m-%d %H:%M:%S"

_parsed = urlparse(os.getenv("RTSP_URL", ""))
HOST = _parsed.hostname
USER = _parsed.username or "admin"
PASS = _parsed.password or ""


# ── Parse dos frames XM ──────────────────────────────────────────────────────

def decode_xm_ts(v):
    """Hipótese do layout de data/hora empacotada do header XM."""
    try:
        return datetime(
            (v >> 26) + 2000, (v >> 22) & 0xF, (v >> 17) & 0x1F,
            (v >> 12) & 0x1F, (v >> 6) & 0x3F, v & 0x3F,
        )
    except ValueError:
        return None


class FrameScanner:
    """Igual ao StreamDemux, mas devolve cada frame (tipo, header, payload)."""

    def __init__(self):
        self.buf = bytearray()
        self.skipped = 0

    def feed(self, chunk):
        buf = self.buf
        buf += chunk
        out = []
        n = len(buf)
        i = 0
        while i + 8 <= n:
            if buf[i] == 0 and buf[i + 1] == 0 and buf[i + 2] == 1 and 0xF0 <= buf[i + 3] <= 0xFF:
                t = buf[i + 3]
                if t == 0xFC:
                    if i + 16 > n:
                        break
                    hlen, dlen = 16, struct.unpack_from("<I", buf, i + 12)[0]
                elif t == 0xFD:
                    hlen, dlen = 8, struct.unpack_from("<I", buf, i + 4)[0]
                else:
                    hlen, dlen = 8, struct.unpack_from("<H", buf, i + 6)[0]
                if i + hlen + dlen > n:
                    break
                out.append((t, bytes(buf[i:i + hlen]), bytes(buf[i + hlen:i + hlen + dlen])))
                i += hlen + dlen
            else:
                self.skipped += 1
                i += 1
        del buf[:i]
        return out


def iframe_info(h):
    v = struct.unpack_from("<I", h, 8)[0]
    ts = decode_xm_ts(v)
    return {
        "b4": h[4], "fps": h[5], "w8": h[6], "h8": h[7],
        "ts": ts.strftime(FMT) if ts else None, "ts_raw": v, "hex": h.hex(),
    }


# ── Playback genérico ────────────────────────────────────────────────────────

def run_playback(*, action, mode, start, end, filename, stop=None, wall_timeout=30,
                 idle_timeout=4, pause_after=None, pause_secs=0, sink=None):
    """Claim + action; lê frames até fim/stop/timeout e devolve métricas."""
    res = {"action": action, "mode": mode, "start": start, "end": end,
           "other_msgs": [], "ctrl_msgs": [], "iframes": [], "type_counts": {},
           "first_headers": {}, "bytes": 0, "video_frames": 0, "p_before_i": 0,
           "end_reason": None, "error": None}
    scanner = FrameScanner()
    t0 = time.monotonic()
    try:
        with xmeye.XMEyeClient(HOST) as c:
            if not c.login(USER, PASS):
                res["error"] = "login falhou"
                return res
            param = {"PlayMode": mode, "FileName": filename if mode == "ByName" else "",
                     "StreamType": 0, "Value": 0, "TransMode": "TCP"}
            if mode == "ByTime":
                param["FileName"] = filename or ""
            t0 = time.monotonic()
            c._send(xmeye.MSG_PLAY_CLAIM, {"Name": "OPPlayBack", "OPPlayBack": {
                "Action": "Claim", "StartTime": start, "EndTime": end, "Parameter": param}})
            _, resp = c._recv()
            res["claim_resp"] = resp if isinstance(resp, dict) else repr(resp[:80])
            if not (isinstance(resp, dict) and resp.get("Ret") in (100, 200)):
                res["end_reason"] = "claim recusado"
                return res
            c._send(xmeye.MSG_PLAY_START, {"Name": "OPPlayBack", "OPPlayBack": {
                "Action": action, "StartTime": start, "EndTime": end, "Parameter": param}})
            c._sock.settimeout(idle_timeout)
            got_data = False
            paused = False
            while True:
                elapsed = time.monotonic() - t0
                if elapsed > wall_timeout:
                    res["end_reason"] = "wall_timeout"
                    break
                if pause_after is not None and not paused and got_data and elapsed > pause_after:
                    paused = True
                    res["pause_started_bytes"] = res["bytes"]
                    time.sleep(pause_secs)
                    t_resume = time.monotonic()
                    res["pause_done_at"] = round(t_resume - t0, 2)
                    wall_timeout += pause_secs
                try:
                    msg_id, length = c._recv_header()
                except socket.timeout:
                    res["end_reason"] = "idle" if got_data else "sem dados"
                    break
                body = xmeye._recv_all(c._sock, length) if length else b""
                if msg_id == xmeye.MSG_PLAY_DATA:
                    if not got_data:
                        res["t_first_byte"] = round(time.monotonic() - t0, 3)
                    got_data = True
                    res["bytes"] += len(body)
                    for t, h, payload in scanner.feed(body):
                        key = f"0x{t:02X}"
                        res["type_counts"][key] = res["type_counts"].get(key, 0) + 1
                        res["first_headers"].setdefault(key, [])
                        if len(res["first_headers"][key]) < 3:
                            res["first_headers"][key].append(h.hex())
                        if t == 0xFC:
                            info = iframe_info(h)
                            info["wall"] = round(time.monotonic() - t0, 3)
                            info["frame_idx"] = res["video_frames"]
                            res["iframes"].append(info)
                            res["video_frames"] += 1
                            if sink:
                                sink(t, info, payload)
                        elif t == 0xFD:
                            if not res["iframes"]:
                                res["p_before_i"] += 1
                            res["video_frames"] += 1
                            if sink:
                                sink(t, None, payload)
                    if stop and stop(res):
                        res["end_reason"] = "stop"
                        break
                elif msg_id == xmeye.MSG_PLAY_CTRL:
                    res["ctrl_msgs"].append({"at": round(time.monotonic() - t0, 3),
                                             "body": body[:120].decode(errors="replace")})
                    if got_data:
                        res["end_reason"] = "ctrl"
                        break
                else:
                    if len(res["other_msgs"]) < 10:
                        res["other_msgs"].append({"msg": msg_id, "at": round(time.monotonic() - t0, 3),
                                                  "body": body[:120].decode(errors="replace")})
    except Exception as e:  # noqa: BLE001 - spike: registra qualquer falha
        res["error"] = f"{type(e).__name__}: {e}"
    res["wall"] = round(time.monotonic() - t0, 3)
    res["skipped_bytes"] = scanner.skipped
    if res["iframes"]:
        res["t_first_iframe"] = res["iframes"][0]["wall"]
    return res


def summarize(res, keep_iframes=3):
    out = {k: v for k, v in res.items() if k != "iframes"}
    out["iframes_count"] = len(res["iframes"])
    out["iframes_head"] = res["iframes"][:keep_iframes]
    out["iframes_tail"] = res["iframes"][-2:] if len(res["iframes"]) > keep_iframes else []
    return out


# ── Codec string a partir do SPS ─────────────────────────────────────────────

def _nal_units(data):
    i, n = 0, len(data)
    starts = []
    while i < n - 3:
        if data[i] == 0 and data[i + 1] == 0 and (data[i + 2] == 1 or (data[i + 2] == 0 and i + 3 < n and data[i + 3] == 1)):
            sc = 3 if data[i + 2] == 1 else 4
            starts.append((i, i + sc))
            i += sc
        else:
            i += 1
    for k, (s, p) in enumerate(starts):
        e = starts[k + 1][0] if k + 1 < len(starts) else n
        yield data[p:e]


def _unescape(nal):
    out = bytearray()
    zeros = 0
    for b in nal:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def hevc_codec_string(data):
    for nal in _nal_units(data):
        if len(nal) < 16:
            continue
        nal_type = (nal[0] >> 1) & 0x3F
        if nal_type != 33:  # SPS
            continue
        rbsp = _unescape(nal[2:])
        ptl = rbsp[1:13]  # depois de vps_id/max_sub_layers/nesting (1 byte)
        space = ptl[0] >> 6
        tier = (ptl[0] >> 5) & 1
        profile_idc = ptl[0] & 0x1F
        compat = int.from_bytes(ptl[1:5], "big")
        rev = int(f"{compat:032b}"[::-1], 2)
        constraint = list(ptl[5:11])
        level = ptl[11]
        while constraint and constraint[-1] == 0:
            constraint.pop()
        parts = [
            "hvc1",
            ("" if space == 0 else "ABC"[space - 1]) + str(profile_idc),
            f"{rev:X}",
            ("H" if tier else "L") + str(level),
        ] + [f"{b:X}" for b in constraint]
        return ".".join(parts)
    return None


# ── Página de teste para o celular ───────────────────────────────────────────

TESTE_HTML = """<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Teste HEVC - cam-app spike</title>
<style>
 body{font-family:system-ui,sans-serif;background:#0d0d0d;color:#eee;padding:12px;margin:0}
 h2{font-size:1rem;margin:16px 0 6px} video{width:100%;background:#111}
 pre{background:#161616;padding:8px;font-size:.8rem;white-space:pre-wrap;word-break:break-all}
 .ok{color:#22c55e}.bad{color:#ef4444}
</style></head><body>
<h1 style="font-size:1.1rem">Teste HEVC (spike C-0002)</h1>
<pre id="caps"></pre>
<h2>1. &lt;video src&gt; progressivo</h2>
<video id="v1" controls muted playsinline src="amostra_frag.mp4"></video>
<pre id="r1">aguardando...</pre>
<h2>2. MSE (fetch + appendBuffer)</h2>
<video id="v2" controls muted playsinline></video>
<pre id="r2">aguardando...</pre>
<script>
const CODEC = "__CODEC__";
const caps = document.getElementById('caps');
const tests = [CODEC, 'hvc1.1.6.L150.90', 'hvc1.1.6.L153.B0', 'hev1.1.6.L150.90'];
let lines = ['User-Agent: ' + navigator.userAgent, ''];
for (const c of tests) {
  const t = 'video/mp4; codecs="' + c + '"';
  const mse = window.MediaSource ? MediaSource.isTypeSupported(t) : 'sem MSE';
  const cp = document.createElement('video').canPlayType(t) || '(vazio)';
  lines.push((c === CODEC ? '>> ' : '   ') + c + '  MSE=' + mse + '  canPlayType=' + cp);
}
caps.textContent = lines.join('\\n');

function watch(v, out) {
  const log = [];
  const show = () => {
    const q = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : {};
    out.innerHTML = log.join('\\n') + '\\nresolução: ' + v.videoWidth + 'x' + v.videoHeight +
      '\\ntempo: ' + v.currentTime.toFixed(1) + 's  quadros: ' + (q.totalVideoFrames ?? '?') +
      '  descartados: ' + (q.droppedVideoFrames ?? '?');
  };
  ['loadedmetadata','canplay','playing','waiting','stalled','ended'].forEach(e =>
    v.addEventListener(e, () => { log.push(e + ' @ ' + performance.now().toFixed(0) + 'ms'); show(); }));
  v.addEventListener('error', () => {
    log.push('<span class="bad">ERRO: ' + (v.error && (v.error.code + ' ' + v.error.message)) + '</span>'); show();
  });
  v.addEventListener('timeupdate', show);
  return log;
}

watch(document.getElementById('v1'), document.getElementById('r1'));
document.getElementById('v1').play().catch(e => {});

(async () => {
  const v = document.getElementById('v2');
  const out = document.getElementById('r2');
  const log = watch(v, out);
  if (!window.MediaSource) { out.textContent = 'Navegador sem MediaSource'; return; }
  const type = 'video/mp4; codecs="' + CODEC + '"';
  if (!MediaSource.isTypeSupported(type)) { out.innerHTML = '<span class="bad">MSE não suporta ' + type + '</span>'; return; }
  const ms = new MediaSource();
  v.src = URL.createObjectURL(ms);
  await new Promise(r => ms.addEventListener('sourceopen', r, { once: true }));
  const sb = ms.addSourceBuffer(type);
  const resp = await fetch('amostra_frag.mp4');
  const reader = resp.body.getReader();
  let first = true;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    sb.appendBuffer(value);
    await new Promise(r => sb.addEventListener('updateend', r, { once: true }));
    if (first) { first = false; log.push('primeiro append ok'); v.play().catch(() => {}); }
  }
  ms.endOfStream();
  log.push('<span class="ok">stream completo anexado</span>');
})().catch(e => { document.getElementById('r2').innerHTML += '\\n<span class="bad">' + e + '</span>'; });
</script></body></html>
"""


# ── Experimentos ─────────────────────────────────────────────────────────────

def pick_files(day):
    with xmeye.XMEyeClient(HOST) as c:
        if not c.login(USER, PASS):
            raise SystemExit("login na câmera falhou")
        t = time.monotonic()
        files = c.search_recordings(datetime.combine(day, datetime.min.time()))
        search_secs = round(time.monotonic() - t, 2)
    if len(files) < 4:
        raise SystemExit(f"poucas gravações em {day}: {len(files)}")
    # Arquivo perto das 14:30 com 2 sucessores contíguos
    target = f"{day.isoformat()} 14:30:00"
    idx = min(range(len(files) - 3), key=lambda i: abs(
        (datetime.strptime(files[i]["BeginTime"], FMT) - datetime.strptime(target, FMT)).total_seconds()))
    return files, idx, search_secs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--date", default=(date.today() - timedelta(days=1)).isoformat())
    ap.add_argument("--skip-pause", action="store_true")
    ap.add_argument("--only-pause", default="",
                    help="só mede pausas (segundos separados por vírgula, ex.: 5,10,30)")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    day = date.fromisoformat(args.date)
    results = {"host": HOST, "date": args.date}

    files, idx, search_secs = pick_files(day)
    F, F2, F3 = files[idx], files[idx + 1], files[idx + 2]

    if args.only_pause:
        # Pausa sem ler o socket: a câmera continua mandando depois? Compara com o tamanho do arquivo.
        results["pause_tolerance"] = []
        for secs in [int(s) for s in args.only_pause.split(",")]:
            print(f"[spike] pausa de {secs} s", flush=True)
            # Arquivo de 5 min (~51 MB): grande o bastante para a pausa cair no meio
            r = run_playback(action="DownloadStart", mode="ByName", start=F["BeginTime"],
                             end=F["EndTime"], filename=F["FileName"], wall_timeout=150 + secs,
                             pause_after=3, pause_secs=secs)
            last = r["iframes"][-1]["ts"] if r["iframes"] else None
            results["pause_tolerance"].append({
                "pause_s": secs, "bytes_before_pause": r.get("pause_started_bytes"),
                "bytes_total": r["bytes"], "last_iframe_ts": last, "file_end": F["EndTime"],
                "end_reason": r["end_reason"], "error": r["error"], "wall": r["wall"]})
        (out / "pause_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return
    results["listing"] = {"count": len(files), "search_secs": search_secs,
                          "F": F, "F2": F2, "F3": F3,
                          "gaps_over_2s": sum(
                              1 for a, b in zip(files, files[1:])
                              if (datetime.strptime(b["BeginTime"], FMT)
                                  - datetime.strptime(a["EndTime"], FMT)).total_seconds() > 2)}
    print(f"[spike] {len(files)} arquivos; F={F['FileName']}", flush=True)

    f_start = datetime.strptime(F["BeginTime"], FMT)
    f_end = datetime.strptime(F["EndTime"], FMT)
    seek = (f_start + timedelta(seconds=150)).strftime(FMT)

    # 1. Início no meio do arquivo: variantes
    def stop_after_iframe(res):
        return len(res["iframes"]) >= 3

    results["seek"] = []
    for mode in ("ByName", "ByTime"):
        for action in ("DownloadStart", "Start"):
            print(f"[spike] 1. seek {mode}/{action}", flush=True)
            r = run_playback(action=action, mode=mode, start=seek, end=F["EndTime"],
                             filename=F["FileName"], stop=stop_after_iframe, wall_timeout=60)
            s = summarize(r)
            if r["iframes"] and r["iframes"][0]["ts"]:
                s["first_iframe_vs_requested_s"] = (
                    datetime.strptime(r["iframes"][0]["ts"], FMT) - datetime.strptime(seek, FMT)).total_seconds()
            results["seek"].append(s)

    # 2/3/4. Download completo de F (método atual): layout, GOP, fps real, vazão, amostra
    print("[spike] 2-4. download completo de F", flush=True)
    sample = {"first_ts": None, "done": False, "frames": 0}
    hevc_path = out / "amostra.hevc"
    fh = open(hevc_path, "wb")

    def sink(t, info, payload):
        if sample["done"]:
            return
        if t == 0xFC:
            ts = datetime.strptime(info["ts"], FMT) if info["ts"] else None
            if sample["first_ts"] is None:
                sample["first_ts"] = ts
            elif ts and (ts - sample["first_ts"]).total_seconds() >= 60:
                sample["done"] = True
                return
        if sample["first_ts"] is None:
            return  # descarta P-frames antes do primeiro I-frame
        fh.write(payload)
        sample["frames"] += 1

    full = run_playback(action="DownloadStart", mode="ByName", start=F["BeginTime"], end=F["EndTime"],
                        filename=F["FileName"], wall_timeout=300, sink=sink)
    fh.close()
    s = summarize(full, keep_iframes=5)
    ifr = full["iframes"]
    if len(ifr) >= 2 and ifr[0]["ts"] and ifr[-1]["ts"]:
        t_first = datetime.strptime(ifr[0]["ts"], FMT)
        t_last = datetime.strptime(ifr[-1]["ts"], FMT)
        span = (t_last - t_first).total_seconds()
        frames_between = ifr[-1]["frame_idx"] - ifr[0]["frame_idx"]
        gops = [b["frame_idx"] - a["frame_idx"] for a, b in zip(ifr, ifr[1:])]
        gop_secs = [(datetime.strptime(b["ts"], FMT) - datetime.strptime(a["ts"], FMT)).total_seconds()
                    for a, b in zip(ifr, ifr[1:]) if a["ts"] and b["ts"]]
        s["analysis"] = {
            "file_begin": F["BeginTime"], "file_end": F["EndTime"],
            "first_iframe_ts": ifr[0]["ts"], "last_iframe_ts": ifr[-1]["ts"],
            "first_vs_begin_s": (t_first - f_start).total_seconds(),
            "last_vs_end_s": (t_last - f_end).total_seconds(),
            "ts_span_s": span, "frames_between_first_last_iframe": frames_between,
            "real_fps": round(frames_between / span, 3) if span else None,
            "header_fps_values": sorted({i["fps"] for i in ifr}),
            "header_b4_values": sorted({i["b4"] for i in ifr}),
            "header_w8_h8": sorted({(i["w8"], i["h8"]) for i in ifr}),
            "gop_frames_min_max": [min(gops), max(gops)] if gops else None,
            "gop_secs_min_max": [min(gop_secs), max(gop_secs)] if gop_secs else None,
            "ts_monotonic": all(
                a["ts"] <= b["ts"] for a, b in zip(ifr, ifr[1:]) if a["ts"] and b["ts"]),
            "mb_per_s": round(full["bytes"] / 1e6 / full["wall"], 3) if full["wall"] else None,
            "x_realtime": round((f_end - f_start).total_seconds() / full["wall"], 2) if full["wall"] else None,
            "total_mb": round(full["bytes"] / 1e6, 2),
        }
    results["full_download"] = s
    results["sample"] = {"path": str(hevc_path), "frames": sample["frames"],
                         "bytes": hevc_path.stat().st_size}

    # ffprobe + codec string + remux
    data = hevc_path.read_bytes()
    results["codec_string"] = hevc_codec_string(data)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-f", "hevc", "-show_streams", "-of", "json", str(hevc_path)],
        capture_output=True, text=True)
    try:
        st = json.loads(probe.stdout)["streams"][0]
        results["ffprobe"] = {k: st.get(k) for k in (
            "codec_name", "profile", "level", "width", "height", "pix_fmt", "r_frame_rate")}
    except Exception:  # noqa: BLE001
        results["ffprobe"] = {"error": probe.stderr[:300]}

    fps = (results["full_download"].get("analysis") or {}).get("header_fps_values", [12])[0] or 12
    remux_variants = {
        "basic": ["-f", "hevc", "-r", str(fps), "-i", "pipe:0", "-c", "copy", "-tag:v", "hvc1",
                  "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"],
        "genpts": ["-fflags", "+genpts", "-f", "hevc", "-r", str(fps), "-i", "pipe:0", "-c", "copy",
                   "-tag:v", "hvc1", "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                   "-f", "mp4", "pipe:1"],
    }
    results["remux"] = {}
    for name, args_ in remux_variants.items():
        t = time.monotonic()
        p = subprocess.run(["ffmpeg", "-y", "-loglevel", "warning"] + args_, input=data,
                           capture_output=True)
        dt = round(time.monotonic() - t, 3)
        target = out / f"amostra_frag_{name}.mp4"
        target.write_bytes(p.stdout)
        pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                             "stream=codec_name,codec_tag_string,width,height,avg_frame_rate:format=duration",
                             "-of", "json", str(target)], capture_output=True, text=True)
        results["remux"][name] = {"ret": p.returncode, "secs": dt, "bytes": len(p.stdout),
                                  "stderr": p.stderr.decode(errors="replace")[:400],
                                  "probe": json.loads(pr.stdout) if pr.stdout else pr.stderr[:200]}
    chosen = "basic" if results["remux"]["basic"]["ret"] == 0 and results["remux"]["basic"]["bytes"] else "genpts"
    (out / "amostra_frag.mp4").write_bytes((out / f"amostra_frag_{chosen}.mp4").read_bytes())
    results["remux_chosen"] = chosen
    (out / "teste.html").write_text(TESTE_HTML.replace("__CODEC__", results["codec_string"] or "hvc1.1.6.L150.90"))

    # 5. ByTime atravessando a fronteira F -> F2
    best_mode = "ByTime"
    cross_start = (f_end - timedelta(seconds=20)).strftime(FMT)

    def stop_cross(res):
        if res["iframes"] and res["iframes"][-1]["ts"]:
            return datetime.strptime(res["iframes"][-1]["ts"], FMT) > f_end + timedelta(seconds=30)
        return False

    results["cross"] = []
    for action in ("DownloadStart", "Start"):
        print(f"[spike] 5. atravessar arquivos ByTime/{action}", flush=True)
        r = run_playback(action=action, mode=best_mode, start=cross_start, end=F2["EndTime"],
                         filename="", stop=stop_cross, wall_timeout=90)
        s = summarize(r)
        last_ts = r["iframes"][-1]["ts"] if r["iframes"] else None
        s["crossed"] = bool(last_ts and datetime.strptime(last_ts, FMT) > f_end + timedelta(seconds=5))
        s["last_iframe_ts"] = last_ts
        results["cross"].append(s)

    # 6. Duas sessões simultâneas
    print("[spike] 6. duas sessões simultâneas", flush=True)
    both = {}

    def worker(key, f):
        both[key] = summarize(run_playback(action="DownloadStart", mode="ByName", start=f["BeginTime"],
                                           end=f["EndTime"], filename=f["FileName"], wall_timeout=12))

    ta = threading.Thread(target=worker, args=("A", F2))
    tb = threading.Thread(target=worker, args=("B", F3))
    ta.start()
    time.sleep(3)
    tb.start()
    ta.join()
    tb.join()
    results["concurrent"] = {k: {"bytes": v["bytes"], "error": v["error"], "end_reason": v["end_reason"],
                                 "claim_resp": v.get("claim_resp"), "t_first_byte": v.get("t_first_byte"),
                                 "wall": v["wall"]} for k, v in both.items()}

    # 7. Pausa de 60 s sem ler o socket
    if not args.skip_pause:
        print("[spike] 7. pausa de 60 s", flush=True)
        r = run_playback(action="DownloadStart", mode="ByName", start=F["BeginTime"], end=F["EndTime"],
                         filename=F["FileName"], wall_timeout=210, pause_after=3, pause_secs=60)
        results["pause"] = {"bytes_before_pause": r.get("pause_started_bytes"),
                            "bytes_total": r["bytes"], "error": r["error"],
                            "end_reason": r["end_reason"], "pause_done_at": r.get("pause_done_at"),
                            "wall": r["wall"]}

    (out / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str))
    print(json.dumps(results, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
