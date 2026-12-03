"""Smoke da interface: elementos-chave no HTML e sintaxe do JS inline.

Sem framework de teste JS (seria dependência nova). As checagens visuais ficam
para o navegador.
"""
import re
import shutil
import subprocess

import pytest


def index_html(auth_client):
    resp = auth_client.get("/")
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def test_player_uses_mse_with_hevc_codec(auth_client):
    html = index_html(auth_client)

    assert 'id="playback-feed"' in html
    assert "HEVC_CODEC = 'hvc1.1.6.L63'" in html
    assert "/api/stream?start=" in html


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
