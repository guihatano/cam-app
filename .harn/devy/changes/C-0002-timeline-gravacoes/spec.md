# Spec: Timeline de gravações com reprodução instantânea

> **Revisão 1 (2026-12-03):** depois de testar a 1ª fatia (lista tocando via stream), o usuário pediu um layout mais próximo do iCSee (`WhatsApp Image 2026-12-03 at 18.37.23.jpeg`): **player único fixo no topo** (ao vivo por padrão, a gravação toca no mesmo lugar), **linha do tempo vertical** e **cards de evento com miniatura**, para ver o que aconteceu antes de abrir o vídeo. Esta versão substitui a régua horizontal da versão original. O streaming (`/api/stream`, player MSE) não muda.

## Objective

No app iCSee, a tela da câmera tem o vídeo fixo no topo: ao vivo por padrão, e a gravação toca no mesmo lugar quando você escolhe um horário. Abaixo fica uma linha do tempo vertical do dia, com uma faixa onde há gravação, os alarmes marcados em outra cor e, ao lado, **cards com a foto de cada evento**. Dá para ver o que aconteceu antes de abrir o vídeo.

No cam-app, antes desta mudança:

1. "Ao vivo" e "Gravações" são abas separadas, cada uma com seu próprio vídeo.
2. "Gravações" é uma **lista** de segmentos de 5 min. Tocar um segmento **baixava o arquivo inteiro** e transcodava HEVC → H.264 (~50 s), sem como começar no meio.

**O que vamos construir:**

- **Player único fixo no topo da página** (sticky):
  - Mostra o **ao vivo por padrão**. Escolher um horário na timeline troca para a **gravação no mesmo lugar**, e o botão **"● Ao vivo"** volta.
  - **Aba "Ao vivo": as duas lentes**, empilhadas no celular em pé e lado a lado em tela larga, como antes. **Aba "Gravações": uma lente por vez** (faixa 16:9 com botão **"⇅ lente"**), no ao vivo e na gravação, para sobrar espaço para a timeline. Em tela larga, lado a lado nas duas abas. Tocar no vídeo abre aquela lente em tela cheia. *(Ajuste pedido pelo usuário depois do T-006: o ao vivo mantém as 2 câmeras.)*
  - Ao vivo e gravação usam o **mesmo layout**: a gravação (um quadro com as duas lentes empilhadas) é desenhada em `<canvas>` por lente, igual às `<img>` do ao vivo. Zoom digital, troca de lente e ampliar funcionam nos dois.
- **Barra de ações** logo abaixo do player:
  - Ao vivo: 📷 snapshot e SD/HD.
  - Gravação: horário tocando, ▶/❚❚, −30 s / +30 s, 1x/2x/4x, 📷 snapshot, ⬇ Baixar e "● Ao vivo".
- **Abas** abaixo da barra: **"Ao vivo"** (status e "Reconectar") e **"Gravações"** (timeline). Abrir a aba "Ao vivo" também volta o player para o ao vivo.
- **Timeline vertical** na aba "Gravações":
  - "‹ Hoje ›" (dia anterior/próximo) e seletor de data.
  - Régua com horas à esquerda, **mais recente em cima**. Uma faixa vertical clara onde há gravação contínua e escura (teal) nos eventos de movimento/alarme.
  - **Cursor fixo** com o horário escrito. Rolar a régua (rolagem nativa do celular) passa o tempo por baixo do cursor; ao parar de rolar, toca dali. Tocar num ponto da régua toca daquele horário.
  - Durante a reprodução, a régua rola sozinha para o cursor acompanhar o horário que está tocando.
  - Escala fixa (180 px por hora, rótulo a cada hora). O zoom por botões + / − e pinça foi feito e retirado por decisão do usuário em 2026-12-03: só mudava a régua (os cards têm tamanho fixo), confundia e não fazia falta.
- **Cards de evento** à direita da régua, numa **fila sincronizada** com ela (como no iCSee; decisão do usuário em 2026-12-03, depois de testar os cards empurrados e o agrupamento "+N"): a régua e a fila rolam cada uma por si, a coluna arrastada manda e a outra acompanha, e o card ao lado do cursor é sempre o do horário do cursor (dentro do card, topo = fim do evento e base = início; a folga entre cards = tempo sem eventos):
  - Um card por **evento de movimento/alarme**. Arquivos `[M]`/`[A]` colados (folga ≤ 2 s) viram um evento só.
  - O card mostra a **foto que a própria câmera tira no evento** (JPG no cartão SD, 640×720 com as duas lentes), recortada na mesma lente do player, com hora de início e duração (`18:34:40  0'54"`).
  - Tocar no card toca a gravação a partir do início do evento.
  - Evento sem foto mostra um placeholder.
  - **Cards da gravação contínua** (decisão do usuário em 2026-12-04, para ficar igual ao iCSee): um card por arquivo regular, com o **1º quadro do vídeo** como foto (o cartão só tem JPG dos eventos). O servidor gera em `/api/frame?ts=<início do arquivo>`: arquivo resolvido pela lista da câmera, baixa só o 1º I-frame (~140 KB) e decodifica um quadro com `nice` (~0,2 s de CPU no x86, ~1 s no A53), cache em `recordings/thumbs/<horário>_v.jpg` (~70 KB). Card de evento tem uma faixa teal. A foto só é pedida quando o card fica 300 ms na tela, então rolar o dia não enfileira centenas de fotos.
- **Reprodução a partir do ponto escolhido em até 5 s**, por streaming: o servidor só **reempacota** o HEVC da câmera em MP4 fragmentado (`ffmpeg -c copy`, sem transcodar) e o Chrome do Android decodifica HEVC por hardware. *(Já entregue na 1ª fatia.)*
- **Avanço contínuo:** ao fim de um arquivo, segue sozinho para o próximo, pulando buracos sem gravação até o próximo trecho gravado do mesmo dia.
- **"⬇ Baixar este trecho":** baixa o arquivo que está tocando pelo fluxo antigo (`/playback`, MP4 H.264 em cache em `recordings/`), para salvar/compartilhar.

**Usuário:** o dono da casa (usuário único `admin`), no **Chrome do Android**, na LAN de casa.

**Sucesso:**
- Abrir o app e ver o ao vivo no topo, com a lente escolhida.
- Abrir "Gravações" e ver os cards do dia com fotos.
- Achar pelo card o evento das 14:15 (carteiro) e tocar: o vídeo começa no mesmo lugar do ao vivo em até 5 s.
- Deixar rodando: passa para o arquivo seguinte sem ação, e o cursor acompanha o relógio gravado na imagem (OSD).
- "● Ao vivo" volta ao ao vivo.

### Premissas

1. A câmera grava contínuo, em HEVC/H.265, com as duas lentes empilhadas num frame só (2304×2592). Em eventos de movimento, ela corta o arquivo regular, grava arquivos `[M]` e tira **fotos JPG** (`/idea1/...[M]...jpg`, 640×720, ~64 KB, uma a cada ~5 s de evento), listáveis com `OPFileQuery` `Type: "jpg"`. Medido em 2026-12-02: 53 eventos de 10–47 s.
2. Navegador principal: Chrome no Android, que decodifica HEVC (`hvc1`) por hardware (gate aprovado). Navegador sem HEVC (PC) também toca, com o servidor convertendo para H.264 (ver 3). O ao vivo (MJPEG) continua funcionando em qualquer navegador.
3. Para o celular, nada de transcodar no streaming: o HEVC só é reempacotado. Para navegador sem HEVC, o servidor converte para H.264 720p (`/api/stream?codec=h264`), por decisão do usuário em 2026-12-03 depois de ver o aviso no PC. Medido no servidor (8x Cortex-A53): ~1,6x o tempo real usando quase todos os núcleos, então no PC só 1x (2x/4x somem) e o ffmpeg roda com `nice`. As miniaturas são as fotos da própria câmera.
4. Escrita em disco: só o cache de miniaturas em `recordings/thumbs/` (~8 MB/dia, pode ser apagado a qualquer momento, como o cache de MP4). O stream continua só em memória.
5. Sem dependências novas (nem Python nem JS). Front continua em JS puro dentro de `templates/index.html`.
6. Continua em HTTP puro na LAN, com o login atual protegendo as rotas novas.
7. Horários são os da câmera (sem fuso), tratados como texto `YYYY-MM-DD HH:MM:SS`.

### Spike (feito)

`spike.md` registra as medições: a câmera busca sozinha no meio do arquivo (1º I-frame em 0,9 s), o fps real é 12,5 (o header diz 12), o vídeo é HEVC Main 2304×2592 (`hvc1.1.6.L63`), a vazão é 5,25x o tempo real e pausar a leitura da câmera trava o stream. **Gate HEVC aprovado no celular.** Depois do feedback, também foi verificado que fotos de evento podem ser baixadas pelo mesmo `OPPlayBack`/`DownloadStart`: chegam como header XM `0xFE` de 16 bytes seguido do JPEG.

## Tech Stack

- Python 3, Flask 3.1.x (servidor de dev do Werkzeug com `threaded=True`, via systemd), python-dotenv.
- ffmpeg do sistema: remux HEVC Annex-B → MP4 fragmentado (`-c copy -tag:v hvc1`, fragmentos de 1 s).
- Protocolo XMEye/DVRIP em `xmeye.py` (`XMEyeClient`, `StreamDemux`).
- Front: HTML/CSS/JS puro em `templates/index.html`. Player com `fetch` + MSE (`MediaSource`/`SourceBuffer`) num `<video>` oculto, desenhado em `<canvas>` por lente (`requestVideoFrameCallback`). Timeline com rolagem nativa (`overflow-y: auto`). Sem bibliotecas.
- Testes: pytest (já em `requirements-dev.txt`). Smoke do front com `node --check`.

## Commands

```bash
# Dev: rodar o app local (porta 5000; o celular acessa por http://<ip-do-pc>:5000)
venv/bin/python app.py

# Instalar dependências de dev (inclui as de produção)
venv/bin/pip install -r requirements-dev.txt

# Testes
venv/bin/python -m pytest -q

# Deploy (rodado pelo usuário no terminal dele, não pelo agente)
DEPLOY_HOST=192.168.68.115 ./deploy.sh
```

## API

`GET /api/recordings?date=YYYY-MM-DD` (existente, campos novos compatíveis)

```json
{"date": "2026-12-02",
 "recordings": [
   {"start": "2026-12-02 14:35:00", "end": "2026-12-02 14:39:45",
    "filename": "/idea0/2026-12-02/001/14.35.00-14.39.45[R][@504c][0].h264", "type": "R"}
 ],
 "events": [
   {"start": "2026-12-02 14:39:45", "end": "2026-12-02 14:40:05", "type": "M",
    "thumb": "2026-12-02 14:39:45"}
 ]}
```

- `type` de cada gravação: `R` regular, `M` movimento, `A` alarme, `H` manual, `""` sem marcação. *(Já entregue.)*
- `events`: arquivos `M`/`A` consecutivos (folga ≤ 2 s) agrupados, do mais antigo para o mais recente. `thumb` é o `BeginTime` da primeira foto JPG da câmera dentro de `[início − 1 s, fim]` do evento, ou `null`.
- A lista de fotos vem de `OPFileQuery` `Type: "jpg"`, paginada como a de vídeos, e fica no mesmo cache do dia.

`GET /api/thumb?ts=YYYY-MM-DD HH:MM:SS` (novo)

- Devolve a foto JPG da câmera cujo `BeginTime` é `ts` (`image/jpeg`, `Cache-Control: max-age=31536000, immutable`).
- O arquivo é **sempre resolvido a partir da lista de fotos da própria câmera**: o cliente nunca manda nome de arquivo.
- Primeira vez: baixa da câmera via `download_recording` e para assim que o JPEG fecha (`FF D9`), em vez de esperar o idle-timeout de 3 s. Grava em `recordings/thumbs/YYYY-MM-DD_HH-MM-SS.jpg`. Depois serve do disco.
- Um download de foto por vez no servidor (lock), para não abrir dezenas de sessões na câmera quando a tela carrega vários cards.
- Prioridade do vídeo (ajuste de 2026-12-04, depois do deploy das fotos da gravação contínua deixar vídeo e fotos lentos): o navegador pede no máximo 2 fotos por vez, a do card que apareceu por último primeiro, descarta as de cards que saíram da tela e não pede nenhuma enquanto o vídeo pedido começa; no servidor, a foto espera o stream que está começando (até 10 s), usa a lista do dia em cache mesmo vencida, desiste da câmera em 4 s e decodifica fora do lock (com `nice 19`). Medido localmente: o vídeo começou em 2,3–3,8 s com fotos pendentes, contra 2,6–30,7 s antes.
- `ts` inválido → 400. Foto inexistente → 404.

`GET /api/stream?start=YYYY-MM-DD HH:MM:SS` (entregue na 1ª fatia, sem mudança)

- Resposta `video/mp4` (MP4 fragmentado, HEVC `hvc1` sem transcodificação), `Cache-Control: no-store`, em streaming.
- Começa no I-frame mais próximo **antes ou igual** a `start`, no máximo 5 s antes.
- Transmite até o fim do arquivo que contém `start` (um arquivo por resposta). `start` num buraco começa no próximo arquivo. Depois da última gravação → 404.
- Headers `X-Stream-Start` (horário real do 1º quadro) e `X-Stream-End` (`EndTime` do arquivo; o cliente pede o próximo a partir dele).
- Um stream ativo por vez. Cliente desconectou → servidor fecha a conexão com a câmera e o ffmpeg em até 5 s.

`GET /playback?filename=&start=&end=&download=1` (existente)

- Novo parâmetro opcional `download=1`: mesmo MP4 H.264 em cache, servido como anexo (`Content-Disposition: attachment`).

## Interface

Celular em pé, aba "Gravações" (na aba "Ao vivo" o player mostra as duas lentes empilhadas):

```
┌──────────────────────────────┐ ← sticky (fica no topo ao rolar)
│                              │
│     lente de cima (16:9)     │   ao vivo (MJPEG) ou gravação (canvas)
│                      [⇅]     │
└──────────────────────────────┘
 Ao vivo:   [📷] [SD]                      ● Ao vivo
 Gravação:  14:15:18  [−30][❚❚][+30]  [1x] [📷] [⬇]  [● Ao vivo]
 ┌ Ao vivo ┬ Gravações ┐
 [‹]  Hoje  [›]   [📅]
 ┌───────┬──┬──────────────────┐
 │ 15:00 │░░│ ┌──────────────┐ │
 │       │░░│ │ [foto]       │ │
 │ 14:15─┼▓▓┼▶│ 14:15:16 0'22"│ │ ← cursor fixo + horário
 │       │░░│ └──────────────┘ │
 │ 14:00 │░░│ ┌──────────────┐ │
 │       │▓▓│ │ [foto]       │ │
 │       │░░│ │ 13:52:10 0'15"│ │
 │ 13:00 │░░│ └──────────────┘ │   [+]
 │       │  │                  │   [−]
 └───────┴──┴──────────────────┘
  ░ gravação contínua  ▓ evento  (vazio) sem gravação
```

- A régua rola na vertical (rolagem nativa). O tempo cresce para cima. O cursor fica fixo perto do topo da área da timeline.
- **Selecionar um horário:**
  - Parar de rolar (~400 ms sem rolar, depois de rolagem do usuário) toca no horário sob o cursor.
  - Tocar num ponto da régua toca daquele horário.
  - Tocar num card toca no início do evento.
- Rolagem programática (o cursor acompanhando a reprodução) não dispara reprodução, e não acontece enquanto o dedo está na régua.
- Tocar num buraco sem gravação leva ao próximo trecho gravado (o servidor resolve). Depois do último trecho do dia, mostra "Sem gravações depois deste horário".
- Ao abrir "Gravações" ou trocar de dia, carrega `/api/recordings` daquele dia e posiciona o cursor na gravação mais recente, **sem autoplay**.
- O card mostra a foto recortada na lente selecionada no player (metade de cima ou de baixo da foto 640×720) e acompanha a troca de lente.
- Navegador sem HEVC: o player pede H.264 convertido pelo servidor (640×720, só 1x; a foto 📷 sai em 640×360). Navegador sem MSE nem H.264: o player mostra "Este navegador não reproduz as gravações. Use o Chrome ou baixe o trecho."

## Project Structure

```
app.py                     → /api/recordings com events (+ lista de fotos no cache do dia);
                             /api/thumb com cache em recordings/thumbs; download=1 no /playback
                             (/api/stream e type já entregues)
xmeye.py                   → busca paginada genérica por tipo (h264/jpg); download de foto
                             que para no fim do JPEG (timestamp/corte/disconnect já entregues)
templates/index.html       → player único sticky (ao vivo + gravação em canvas por lente),
                             barra de ações, abas, timeline vertical, cards, extras
tests/test_recordings.py   → events, /api/thumb, cache, download=1 (stream já coberto)
tests/test_xmeye.py        → busca paginada por tipo, download de foto
tests/test_ui.py           → smoke dos elementos e node --check
README.md                  → layout novo, timeline, miniaturas, requisito HEVC
.gitignore                 → recordings/ já ignorado (conferir que cobre thumbs/)
.harn/devy/changes/C-0002-timeline-gravacoes/ → spec, plan, todo, spike
```

Não muda: `deploy.sh`, `deploy/`, `requirements*.txt`, `onvif_ptz.py`, login.

## Code Style

Seguir o estilo atual: Flask simples, funções curtas, constantes de módulo, nomes em inglês, comentários e mensagens em português, sem abstrações extras. JS no mesmo estilo do `index.html`: funções nomeadas no escopo do `<script>`, `async/await` com `fetch`, template literals, nada de framework.

```python
def group_events(recordings, pictures, gap=2):
    """Agrupa arquivos M/A colados em eventos e escolhe a 1ª foto de cada um."""
    events = []
    for rec in recordings:
        if rec["type"] not in ("M", "A"):
            continue
        start, end = _parse_ts(rec["start"]), _parse_ts(rec["end"])
        if events and (start - events[-1]["_end"]).total_seconds() <= gap:
            events[-1]["_end"] = max(events[-1]["_end"], end)
            continue
        events.append({"_start": start, "_end": end, "type": rec["type"]})
    ...
```

## Testing Strategy

- **Framework:** pytest + `app.test_client()`, fakes do `XMEyeClient` (sem rede).
- **Unitário:**
  - Agrupamento de eventos: arquivos `M` colados viram um; folga > 2 s separa; `R` no meio separa; `A` conta como evento; escolha da foto (primeira dentro de `[início − 1 s, fim]`, `null` se não houver).
  - Busca paginada por tipo no `xmeye` (fotos > 64 no dia) e download de foto: para no `FF D9`, descarta o header `0xFE`, funciona com o JPEG cortado entre chunks.
- **Integração:**
  - `/api/recordings` devolve `events` com `thumb`.
  - `/api/thumb`: 400 com `ts` inválido; 404 sem foto; 200 `image/jpeg` com cache imutável; segunda chamada serve do disco sem tocar na câmera (fake conta downloads); `ts` nunca vira caminho de arquivo; diretório de cache via `tmp_path` (monkeypatch).
  - `/playback?download=1` → `attachment`.
- **Smoke do front (`tests/test_ui.py`):** ids-chave no HTML de `/` e `node --check` do JS inline.
- **Navegador local (Chrome headless, skill `browser-automation`):** layout sem erros de console. Lógica MSE testada num harness com H.264 e servidor falso, porque o Chrome do Linux não tem HEVC.
- **Manual no celular (Chrome Android):**
  1. Abrir o app: ao vivo no topo, "⇅" troca de lente, tocar abre em tela cheia.
  2. Aba Gravações de hoje: cards com fotos, faixa contínua e eventos na régua.
  3. Tocar num card: gravação começa em ≤ 5 s no mesmo player, a até 5 s antes do início do evento (conferir no OSD).
  4. Rolar a régua e soltar: toca do horário sob o cursor.
  5. Deixar tocar passando de um arquivo para o próximo: sem ação manual, sem travar mais de 2 s. O cursor acompanha.
  6. Após 10 min tocando, cursor bate com o OSD com diferença ≤ 2 s.
  7. ‹ › trocam o dia.
  8. 2x e 4x sem travar continuamente; ±30 s; snapshot baixa um JPEG da lente; "⬇ Baixar" baixa o MP4.
  9. "● Ao vivo" volta ao ao vivo.
  10. Trocar de horário 5 vezes seguidas e conferir no servidor que não sobram `ffmpeg` nem conexões com a câmera (`pgrep -a -x ffmpeg`, `ss -tn | grep 34567`).
- Rodar `venv/bin/python -m pytest -q` antes de cada commit.

## Boundaries

- **Always:**
  - Rodar os testes antes de commitar.
  - Fechar a conexão DVRIP e matar o ffmpeg sempre que o stream terminar ou o cliente sair.
  - Manter as rotas novas atrás do `before_request` de login.
  - Validar `start`/`date`/`ts` com `datetime.strptime` antes de qualquer chamada à câmera.
  - Resolver arquivos de vídeo e foto sempre pela lista da própria câmera.
  - Manter `/playback` e o cache `recordings/` funcionando (base do "Baixar").
  - Manter o ao vivo funcionando como hoje: MJPEG sob demanda, só com alguém vendo; PTZ; zoom digital; SD/HD.
  - Commits sem linha `Co-Authored-By`.
- **Ask first:**
  - Transcodar ou decodificar vídeo no servidor (inclusive para gerar miniaturas próprias).
  - Qualquer dependência nova (Python ou biblioteca JS).
  - Gravar em disco além de `recordings/` (MP4) e `recordings/thumbs/` (fotos).
  - Mudar `deploy.sh`, `deploy/` ou o serviço systemd.
  - Mexer no PTZ ou no login.
- **Never:**
  - Rodar `deploy.sh` ou comandos no servidor (o usuário faz o deploy).
  - Commitar `.env`, `.secret_key` ou arquivos de `recordings/`.
  - Logar senha da câmera, URL RTSP com senha ou cookie de sessão.
  - Aceitar nome de arquivo do cliente em `/api/stream` ou `/api/thumb`.
  - Deixar processo `ffmpeg` ou socket com a câmera abertos depois que o cliente sai.

## Success Criteria

1. Player único fixo no topo: ao vivo por padrão; escolher um horário toca a gravação no mesmo lugar; "● Ao vivo" volta.
2. Aba "Ao vivo": as duas lentes (empilhadas no celular em pé, lado a lado em tela larga). Aba "Gravações": uma lente por vez com "⇅ lente" no celular em pé. Tocar abre a lente em tela cheia. Ao vivo e gravação com o mesmo layout.
3. Aba "Gravações" com timeline vertical do dia (mais recente em cima), faixa contínua e eventos em cores diferentes, cursor fixo com horário. A lista de segmentos não aparece mais.
4. Cards de evento com a foto da câmera recortada na lente do player, hora de início e duração. Tocar no card toca o evento.
5. No Chrome do Android, escolher um horário (card, toque na régua ou fim da rolagem) começa a reprodução em **≤ 5 s**, a partir de um quadro no máximo 5 s antes do horário escolhido.
6. Reprodução passa de um arquivo para o próximo sem ação do usuário e sem travar mais de 2 s. Buracos são pulados até o próximo trecho do mesmo dia.
7. Cursor acompanha a reprodução, com diferença ≤ 2 s em relação ao OSD após 10 min.
8. ‹ › troca o dia.
9. 1x/2x/4x, ±30 s, snapshot e "⬇ Baixar" funcionam.
10. `/api/recordings` devolve `type` e `events`. `/api/thumb` serve a foto com cache em disco e nunca aceita nome de arquivo.
11. Streaming não escreve em disco e só transcoda para navegador sem HEVC. Após fechar a aba ou trocar de horário, o servidor encerra ffmpeg e conexão DVRIP em ≤ 5 s.
12. Navegador sem HEVC toca a gravação em H.264 convertido pelo servidor, em 1x.
13. `venv/bin/python -m pytest -q` passa.

## Riscos

- **Desenho em canvas da gravação:** desenhar duas metades de um quadro 2304×2592 a 12,5 fps (até 50 fps em 4x) no celular. Na prática é uma cópia na GPU. Se pesar, ficar só no `<video>` com o recorte via CSS na lente selecionada.
- **Muitos cards carregando fotos:** cada foto é uma sessão DVRIP (~0,5 s). Mitigação: `loading="lazy"`, um download por vez no servidor, cache em disco.
- **Sincronia entre cards e régua:** ~~cards empurrados para baixo~~ se afastavam mais de 1 h do horário em tardes movimentadas, e o agrupamento "+N" escondia eventos; resolvido com a fila sincronizada (o card do horário do cursor fica sempre no cursor). Num intervalo longo sem eventos, a fila quase não anda enquanto a régua avança.
- **Rolagem nativa disparando reprodução sem querer:** só toca depois de rolagem iniciada pelo usuário (toque/roda), parada há ~400 ms. Rolagem programática é marcada e ignorada.
- **Limite de conexões da câmera:** stream (1 por vez) + download de foto (1 por vez) + listagem. O spike mostrou 2 sessões simultâneas ok.
- **Servidor de dev do Werkzeug:** só percebe que o cliente saiu na próxima escrita. Coberto por "um stream por vez" e pelo teste manual 10.

## Open Questions

Nenhuma.
