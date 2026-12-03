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
    assert 'id="pb-fullscreen"' in html


@pytest.mark.skipif(shutil.which("node") is None, reason="node não instalado")
def test_inline_script_syntax(auth_client, tmp_path):
    html = index_html(auth_client)
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert scripts
    js = tmp_path / "index.js"
    js.write_text("\n;\n".join(scripts))

    result = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
