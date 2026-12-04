"""Smoke da interface: elementos-chave no HTML e sintaxe do JS inline.

Sem framework de teste JS (seria dependência nova). As checagens visuais ficam
para o navegador.
"""
import json
import re
import shutil
import subprocess

import pytest


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node não instalado")


def index_html(auth_client):
    resp = auth_client.get("/")
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def test_player_uses_mse_with_hevc_codec(auth_client):
    html = index_html(auth_client)

    assert 'id="playback-feed"' in html
    assert "HEVC_CODEC = 'hvc1.1.6.L63'" in html
    assert "fetch('/api/stream?' + q" in html


@needs_node
def test_player_prefers_hevc_then_server_h264(auth_client):
    html = index_html(auth_client)
    mimes = "globalThis.STREAM_MIME = { hevc: 'HEVC', h264: 'H264' }"

    picks = run_js(html, ["pickCodec"],
                   f"({mimes}, [pickCodec(m => true), pickCodec(m => m === 'H264'), pickCodec(m => false)])")

    assert picks == ["hevc", "h264", None]
    assert "h264: 'video/mp4; codecs=\"avc1.42E01F\"'" in html  # baseline 3.1, como o servidor gera
    assert "codec: pb.codec" in html  # o pedido do stream leva o codec escolhido


def test_player_has_own_controls_instead_of_native(auth_client):
    html = index_html(auth_client)
    video_tag = re.search(r'<video[^>]*id="playback-feed"[^>]*>', html).group(0)

    assert "controls" not in video_tag
    assert 'id="pb-play"' in html


@pytest.mark.skipif(shutil.which("node") is None, reason="node não instalado")
def test_inline_script_syntax(auth_client, tmp_path):
    html = index_html(auth_client)
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert scripts
    js = tmp_path / "index.js"
    js.write_text("\n;\n".join(scripts))

    result = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr


def test_single_player_on_top_with_lens_toggle(auth_client):
    html = index_html(auth_client)

    assert 'id="player"' in html
    assert 'id="lens-toggle"' in html
    assert 'id="action-bar"' in html
    # player fica antes das abas (topo da página, compartilhado pelas abas)
    assert html.index('id="cams"') < html.index('class="tabs"')


def test_recording_plays_in_the_single_player(auth_client):
    html = index_html(auth_client)

    assert html.count('class="rec-feed"') == 2  # um canvas por lente
    assert 'id="go-live"' in html
    assert 'id="playback-section"' not in html
    # o <video> MSE mora dentro do player do topo
    player = html[html.index('id="player"'):html.index('class="tabs"')]
    assert 'id="playback-feed"' in player


def test_recordings_tab_has_vertical_timeline_instead_of_list(auth_client):
    html = index_html(auth_client)

    assert 'id="timeline"' in html
    assert 'id="tl-cursor"' in html
    assert 'id="day-prev"' in html
    assert 'id="day-next"' in html
    assert 'id="rec-date"' in html
    assert "rec-list" not in html
    assert "loadRecordings" not in html


def test_default_date_is_local_not_utc(auth_client):
    html = index_html(auth_client)

    # toISOString() é UTC: depois das 21h no Brasil mostraria o dia seguinte
    assert "toISOString().slice(0,10)" not in html


def js_function(html, name):
    """Fonte de uma função nomeada do script inline (até a chave na mesma indentação)."""
    m = re.search(r"\n([ \t]*)function " + name + r"\(.*?\n\1}\n", html, re.S)
    assert m, f"função {name} não encontrada"
    return m.group(0)


def run_js(html, names, expr):
    """Roda funções puras do script inline no node e devolve o resultado de expr."""
    src = "".join(js_function(html, n) for n in names)
    src += f"\nconsole.log(JSON.stringify({expr}));"
    result = subprocess.run(["node", "-e", src], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_timeline_shows_event_cards_with_camera_photo(auth_client):
    html = index_html(auth_client)

    assert ".event-card {" in html
    assert "/api/thumb?ts=" in html
    # a foto só é pedida quando o card fica um instante na tela (não ao rolar o dia todo)
    assert "new IntersectionObserver(" in html
    # a foto tem as duas lentes empilhadas: o card mostra a lente do player
    assert '[data-lens="bottom"]' in html


@needs_node
def test_cards_for_events_and_each_continuous_recording_file(auth_client):
    html = index_html(auth_client)
    recs = ("[{start: '2026-12-03 10:00:00', end: '2026-12-03 10:05:00', type: 'R'},"
            " {start: '2026-12-03 10:05:00', end: '2026-12-03 10:06:00', type: 'M'},"
            " {start: '2026-12-03 10:06:00', end: '2026-12-03 10:10:00', type: 'R'}]")
    evs = "[{start: '2026-12-03 10:05:00', end: '2026-12-03 10:06:00', type: 'M', thumb: '2026-12-03 10:05:02'}]"

    items = run_js(html, ["cardItems"], f"cardItems({recs}, {evs})")

    assert [(i["start"][11:], i["ev"]) for i in items] == [("10:00:00", False), ("10:05:00", True),
                                                          ("10:06:00", False)]
    assert items[0]["thumb"] == "/api/frame?ts=2026-12-03%2010%3A00%3A00"
    assert items[1]["thumb"] == "/api/thumb?ts=2026-12-03%2010%3A05%3A02"


@needs_node
def test_next_photo_is_from_the_card_that_appeared_last(auth_client):
    html = index_html(auth_client)

    picks = run_js(html, ["pickThumb"], """(() => {
        const old = {_visible: true, _seen: 1}, last = {_visible: true, _seen: 3};
        const gone = {_visible: false, _seen: 5};
        return [pickThumb(new Set([old, last, gone]))._seen, pickThumb(new Set([gone])),
                pickThumb(new Set())];
    })()""")

    assert picks == [3, None, None]


def test_photos_queue_waits_for_the_video_and_limits_requests(auth_client):
    html = index_html(auth_client)
    pump = js_function(html, "pumpThumbs")

    # cada foto nova prende uma conexão do navegador por ~2-3 s: poucas por vez
    assert "const TL_THUMB_PARALLEL = 2;" in html
    assert "thumbs.busy < TL_THUMB_PARALLEL" in pump
    # vídeo pedido primeiro: nenhuma foto nova enquanto ele começa
    assert "!videoStarting()" in pump
    # só foto que carregou volta direto (sem fila) ao redesenhar; a que falhou
    # (câmera ocupada) entra na fila de novo
    load = js_function(html, "loadThumb")
    assert "tl.loadedThumbs.add" not in load
    assert "tl.loadedThumbs.add(t.dataset.src)" in pump


@needs_node
def test_cards_show_the_same_lenses_as_the_player(auth_client):
    html = index_html(auth_client)

    lenses = run_js(html, ["cardLens"], "[cardLens('single', 'top'), cardLens('single', 'bottom'), "
                                        "cardLens('side', 'top'), cardLens('stacked', 'bottom')]")

    assert lenses == ["top", "bottom", "both", "both"]
    # duas lentes lado a lado no player (tela larga): card duplo, mesma altura
    assert '.tl-cards[data-lens="both"] .event-card { width: 256px; }' in html


@needs_node
def test_event_duration_uses_icsee_format(auth_client):
    html = index_html(auth_client)

    durs = run_js(html, ["fmtDur"], "[fmtDur(54), fmtDur(188), fmtDur(0), fmtDur(3600)]")

    assert durs == ["0'54\"", "3'08\"", "0'00\"", "60'00\""]


# Fila de cards sincronizada com a régua (como no iCSee): cards de 72 px com
# 8 px de folga, do mais recente (em cima) para o mais antigo. Dentro do card,
# topo = fim do evento e base = início; a folga entre cards = tempo sem eventos.
SPANS = "[[1000, 1100], [500, 600]]"  # [início, fim] em s, mais recente primeiro


@needs_node
def test_card_list_offset_follows_the_time_inside_the_event(auth_client):
    html = index_html(auth_client)

    def offset(sec):
        return run_js(html, ["listOffset"], f"listOffset({SPANS}, {sec}, 72, 8)")

    assert offset(1100) == 0        # fim do evento mais recente: topo do 1º card
    assert offset(1050) == 36       # meio do evento: meio do card
    assert offset(1000) == 72       # início: base do 1º card
    assert offset(800) == 76        # entre eventos: dentro da folga de 8 px
    assert offset(600) == 80        # fim do 2º evento: topo do 2º card
    assert offset(500) == 152       # início do 2º: base do 2º card
    assert offset(2000) == 0        # depois do último evento: preso no 1º card
    assert offset(10) == 152        # antes do 1º evento do dia: preso no último


@needs_node
def test_card_list_position_maps_back_to_time(auth_client):
    html = index_html(auth_client)

    def time(off):
        return run_js(html, ["listTime"], f"listTime({SPANS}, {off}, 72, 8)")

    assert time(36) == 1050
    assert time(76) == 800
    assert time(116) == 550
    assert time(0) == 1100
    assert time(500) == 500         # além do fim da fila: início do último


@needs_node
def test_card_list_stopped_between_cards_snaps_to_the_nearest(auth_client):
    html = index_html(auth_client)

    def snap(off, count=2):
        return run_js(html, ["listSnap"], f"listSnap({count}, {off}, 72, 8)")

    assert snap(36) == 36           # em cima de um card: fica
    assert snap(74) == 72           # folga, mais perto do de cima: base dele (início)
    assert snap(78) == 80           # folga, mais perto do de baixo: topo dele (fim)
    assert snap(100, count=1) == 100  # depois do último card: nada a encostar


@needs_node
def test_next_stream_starts_where_complete_file_ended(auth_client):
    html = index_html(auth_client)
    fns = ["secOfDay", "fmtClock", "nextStart"]

    # chegou até ~3 s do fim do arquivo: pede o seguinte a partir do fim dele
    assert run_js(html, fns, "nextStart('2026-12-02', 52798.5, '2026-12-02 14:40:00')") \
        == "2026-12-02 14:40:00"
    # o corpo terminou antes (a câmera parou): retoma do fim do que chegou
    assert run_js(html, fns, "nextStart('2026-12-02', 52700.7, '2026-12-02 14:40:00')") \
        == "2026-12-02 14:38:20"
    # sem X-Stream-End: retoma do fim do que chegou
    assert run_js(html, fns, "nextStart('2026-12-02', 52700.7, null)") == "2026-12-02 14:38:20"


@needs_node
def test_next_stream_stops_at_midnight(auth_client):
    html = index_html(auth_client)
    fns = ["secOfDay", "fmtClock", "nextStart"]

    # arquivo que atravessa a meia-noite, inteiro: o dia acabou
    assert run_js(html, fns, "nextStart('2026-12-02', 86519, '2026-12-03 00:02:00')") is None
    # interrompido antes da meia-noite: retoma
    assert run_js(html, fns, "nextStart('2026-12-02', 86390.2, '2026-12-03 00:02:00')") \
        == "2026-12-02 23:59:50"


@needs_node
def test_gap_in_recording_is_skipped(auth_client):
    html = index_html(auth_client)
    ranges = "[[100, 200], [300, 400]]"

    def target(t):
        return run_js(html, ["gapTarget"], f"gapTarget({ranges}, {t})")

    assert target(150) is None      # no meio do trecho: nada
    assert target(199.8) == 300     # a < 0,3 s do fim, com trecho seguinte: pula
    assert target(250) == 300       # caiu no buraco: vai para o próximo trecho
    assert target(399.9) is None    # fim do último trecho: espera chegar mais
    assert target(99.99) is None    # arredondamento no início do trecho


def test_recording_bar_has_speed_skip_and_snapshot(auth_client):
    html = index_html(auth_client)
    bar = html[html.index('id="rec-actions"'):html.index('class="tabs"')]

    assert 'id="speed"' in bar
    assert 'id="skip-back"' in bar
    assert 'id="skip-fwd"' in bar
    assert "recSnapshot()" in bar


@needs_node
def test_skip_seeks_inside_buffer_and_streams_outside(auth_client):
    html = index_html(auth_client)

    def plan(t, delta, ranges="[[100, 200]]"):
        return run_js(html, ["skipPlan"], f"skipPlan({ranges}, {t}, {delta})")

    assert plan(150, 30) == {"seek": 180}
    assert plan(150, -30) == {"seek": 120}
    assert plan(190, 30) == {"stream": 220}     # passou do que chegou: novo stream
    assert plan(110, -30) == {"stream": 80}     # antes do buffer (já descartado)
    assert plan(86390, 30, "[]") == {"stream": 86399}  # limitado ao dia
    assert plan(10, -30, "[]") == {"stream": 0}


@needs_node
def test_recording_snapshot_is_named_after_recorded_time(auth_client):
    html = index_html(auth_client)

    name = run_js(html, ["fmtClock", "recSnapshotName"], "recSnapshotName('2026-12-02', 51316.7)")

    assert name == "gravacao_2026-12-02_14-15-16.jpg"


def test_recording_bar_has_download_button(auth_client):
    html = index_html(auth_client)
    bar = html[html.index('id="rec-actions"'):html.index('class="tabs"')]

    assert 'id="rec-download"' in bar
    assert "recDownload()" in bar
