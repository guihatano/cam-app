# Implementation Plan: Timeline de gravações com reprodução instantânea

> **Revisão 1 (2026-12-03):** a 1ª fatia (T-001..T-005: spike, `type`, xmeye, `/api/stream`, player MSE) está entregue e foi validada no celular. Depois do teste, o usuário pediu o layout do iCSee: player único fixo no topo, timeline vertical e cards com foto dos eventos. T-006 em diante foram refeitos para esse desenho. A régua horizontal da versão original saiu. Spec: `spec.md` (revisão 1).

## Overview

Trocar as duas abas com vídeo próprio por **um player fixo no topo**, ao vivo por padrão. A gravação toca no mesmo lugar quando o usuário escolhe um horário na **timeline vertical** da aba "Gravações". Ao lado da régua ficam **cards de evento com a foto que a câmera tira** em cada movimento, para ver o que aconteceu antes de abrir o vídeo. O streaming já entregue (`/api/stream`: remux HEVC sem transcodar, um arquivo por resposta, início em ≤ 2 s) e o player MSE (T-005) são reaproveitados. O que falta é layout, eventos/fotos no backend, timeline, cards, continuidade, zoom e extras.

## Architecture Decisions

Decisões da 1ª fatia, que continuam valendo (detalhes em `spike.md`):

- **Spike e gate feitos.** `DownloadStart` `ByName` com `start` no meio do arquivo busca sozinho (1º I-frame em 0,9 s). fps real 12,5 (`-r 12.5` fixo). HEVC 2304×2592 `hvc1.1.6.L63`, aprovado no Chrome do Android.
- **Um arquivo por resposta de `/api/stream`**, com `X-Stream-Start`/`X-Stream-End`. O cliente encadeia o próximo arquivo e reancora o relógio, então não há deriva.
- **A câmera nunca espera o navegador.** O servidor lê na velocidade máxima, com fila em memória.
- **Um stream ativo por vez.** Um novo encerra o anterior.
- **Player `fetch` + MSE, tempo de mídia = segundo do dia** (`timestampOffset`). `video.currentTime` *é* o horário gravado.
- **Cache da lista do dia em memória**, reusado enquanto o horário pedido estiver coberto.

Decisões novas da revisão 1:

- **Player único sticky, compartilhado pelas abas.** O `.video-wrapper#cams` sai do painel "Ao vivo" e vai para o topo da página, com `position: sticky`. Os painéis viram só conteúdo: status e "Reconectar" em "Ao vivo", timeline em "Gravações". O player tem dois modos:
  - `live`: as `<img>` MJPEG de hoje.
  - `rec`: um `<video>` MSE oculto, desenhado em `<canvas>` por lente.

  "● Ao vivo" (e abrir a aba "Ao vivo") volta para `live`. Com o modo `rec`, o MJPEG é fechado, e o servidor para de decodificar o ao vivo como já faz quando ninguém vê.
- **Lentes por aba.** Na aba "Ao vivo", as duas lentes, empilhadas ou lado a lado, o que der a imagem maior, encaixadas na altura (como antes). Na aba "Gravações", uma lente por vez em tela estreita (`⇅` escolhe qual; lado a lado se cada lente sair com ≥ 60% do tamanho sozinha), para sobrar espaço para a timeline. Ajuste pedido pelo usuário depois do T-006. Tocar numa lente abre tela cheia nela (`requestFullscreen` no `#player`; tenta travar em paisagem), substituindo o "ampliar". A lente escolhida fica em `localStorage`.
- **Gravação em canvas por lente.** Um `<video>` não pode aparecer em dois lugares, e as duas lentes vêm empilhadas no mesmo quadro. Cada `.cam` ganha um `<canvas>` que desenha sua metade do quadro (`drawImage` com recorte) a cada `requestVideoFrameCallback`. Com isso, ao vivo e gravação têm o mesmo layout, e zoom digital (CSS transform), lente e tela cheia funcionam igual. O snapshot da gravação sai direto do canvas.
- **Fotos de evento da própria câmera, não miniaturas geradas.** `OPFileQuery` `Type: "jpg"` lista as fotos (`/idea1/...[M]...jpg`, 640×720, ~64 KB), e `download_recording` baixa (header XM `0xFE` de 16 bytes + JPEG). O download para no `FF D9`, sem esperar o idle-timeout de 3 s, que deixava cada foto em 3–4 s. Fica em cache em `recordings/thumbs/` (o `.gitignore` e o `rsync --exclude` do `recordings/` já cobrem) e é servido com cache HTTP imutável. Um download de foto por vez no servidor (lock).
- **`/api/thumb?ts=`, nunca nome de arquivo.** `ts` é o `BeginTime` da foto e é procurado na lista de fotos do dia (no mesmo cache). O nome do arquivo em disco é derivado do `datetime` validado (`YYYY-MM-DD_HH-MM-SS.jpg`), nunca de texto do cliente.
- **Eventos agrupados no servidor.** `group_events()` junta arquivos `M`/`A` colados (folga ≤ 2 s) e escolhe a primeira foto em `[início − 1 s, fim]`. Isso é função pura com pytest, e o front só desenha.
- **Timeline com rolagem nativa.**
  - Um container `overflow-y: auto` com altura = 24 h × px/hora. O tempo cresce para cima: y = (86400 − segundos) × escala.
  - O cursor é um elemento fixo sobre o container. Horário sob o cursor = f(`scrollTop`).
  - Rolagem do usuário (marcada por `touchstart`/`wheel`/`pointerdown`) que fica parada ~400 ms toca no horário sob o cursor. Rolagem programática (seguir a reprodução) é marcada e ignorada.
  - Rolagem nativa é bem mais fluida no celular que arrastar com JS, e dá inércia de graça.
- **Cards posicionados no horário, empurrados quando se sobrepõem.** `top = max(y(início), fundo do card anterior + 8 px)`, percorrendo do mais recente para o mais antigo. O zoom espalha os cards. A foto aparece recortada na lente do player (CSS `object-position` em cima/embaixo) e acompanha o `⇅`.
- **Lógica testável em Python, UI fina.** Agrupamento de eventos, escolha de foto, paginação e corte do JPEG têm pytest. O front tem smoke (`tests/test_ui.py`: ids-chave e `node --check`), Chrome headless local e harness MSE com H.264 (o Chrome do Linux não tem HEVC). A validação real é no celular, nos checkpoints.

## Dependency Graph

```
(feito) T-001 spike ─► T-003 xmeye ─┐
(feito) T-002 type ─────────────────┴► T-004 /api/stream ─► T-005 player MSE
                                                              │
        ┌─────────────────────────────────────────────────────┘
        ▼
T-006 player único sticky (ao vivo, uma lente, ⇅, tela cheia)
        │
T-007 gravação no player único (canvas por lente, "● Ao vivo")      T-008 backend: eventos + fotos
        │                                                            (xmeye jpg, group_events,
        │                                                             /api/thumb + cache)
        └──────────────────────────┬────────────────────────────────┘
                                   ▼
                     T-009 timeline vertical (régua, cursor, rolar/tocar → play, ‹ Hoje ›)
                                   │
                     T-010 cards de evento com fotos
                                   │
                     T-011 avanço contínuo, buracos, "hoje", reconexão
                                   │
                     T-012 zoom (+/−, pinça)
                                   │
                     T-013 velocidade, ±30 s, snapshot
                                   │
                     T-014 "⬇ Baixar este trecho"
                                   │
                     T-015 README
```

- **Paralelismo real:** T-008 (backend: `xmeye.py`, `app.py`, testes de backend) roda junto com T-006 → T-007 (só `templates/index.html` e `tests/test_ui.py`).
- **Edges por arquivo:** T-006, T-007, T-009 … T-014 editam `templates/index.html`/`tests/test_ui.py` e vão em série. T-014 também edita `app.py`/`tests/test_recordings.py` e vem depois de T-008 pela cadeia. Zoom e extras seriam independentes da continuidade, mas colidiriam no mesmo arquivo.

## Phases

### Phase 1 (feita): streaming — T-001 … T-005

Spike, gate HEVC, `type`, xmeye, `/api/stream`, player MSE. Validada no celular (lista tocando em segundos).

### Phase 2: player único — T-006, T-007 (∥ T-008)

Layout do iCSee no topo: ao vivo com uma lente por vez, depois a gravação no mesmo lugar. Até a timeline existir, a lista de segmentos continua disparando a gravação. Em paralelo, o backend de eventos e fotos.

**Checkpoint (humano, celular contra o app local `http://192.168.68.108:5000`):**
- [ ] Ao vivo no topo, `⇅` troca de lente, tocar abre em tela cheia, PTZ e zoom digital funcionam, SD/HD funciona.
- [ ] ▶ num segmento da lista toca no mesmo player, na lente escolhida. `⇅` troca a lente da gravação. "● Ao vivo" volta.
- [ ] `venv/bin/python -m pytest -q` verde. `curl` logado em `/api/recordings` mostra `events` com `thumb`, e `/api/thumb?ts=...` devolve a foto.

### Phase 3: timeline — T-009, T-010, T-011

Régua vertical, cursor, cards com fotos e avanço contínuo. É o núcleo do pedido.

**Checkpoint (humano, celular):**
- [ ] Gravações de hoje: cards com fotos, faixa contínua e eventos na régua.
- [ ] Tocar num card: começa em ≤ 5 s, a até 5 s antes do início do evento (OSD).
- [ ] Rolar e soltar: toca no horário do cursor. Tocar na régua: toca ali.
- [ ] Atravessa a virada de arquivo sem ação, e o cursor acompanha. Após 10 min, bate com o OSD (≤ 2 s).

### Phase 4: conforto — T-012, T-013, T-014

Zoom, velocidade, ±30 s, snapshot e download.

**Checkpoint (humano, celular):** zoom por botões e pinça; 2x/4x sem travar continuamente; ±30 s; snapshot baixa JPEG da lente; "⬇ Baixar" entrega o MP4.

### Phase 5: documentação e entrega — T-015

**Checkpoint final (humano). Não é tarefa do backlog: é deploy e teste manual.**
- [ ] Usuário roda `DEPLOY_HOST=192.168.68.115 ./deploy.sh` (o agente não faz deploy).
- [ ] Teste manual completo da spec (Testing Strategy, itens 1–10) no celular contra o servidor Armbian, incluindo checar processos/conexões no servidor depois de trocar de horário 5 vezes.

## Risks and Mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| Reorganizar o layout quebra o ao vivo (PTZ, zoom digital, SD/HD, captura sob demanda) | Alto | T-006 só mexe no ao vivo, sem gravação, com checkpoint no celular antes de seguir. A lógica de `updateLive()` (stream só com alguém vendo) fica, com o modo do player entrando na condição. |
| Desenho em canvas pesa no celular (até 50 fps em 4x) | Médio | `requestVideoFrameCallback` desenha só quando há quadro novo e só as lentes visíveis. Alternativa registrada na spec: `<video>` visível com recorte CSS na lente selecionada. |
| Rolagem nativa dispara reprodução sem querer (inércia, rolagem programática) | Médio | Flag de interação do usuário + debounce de 400 ms. Rolagem programática marcada e ignorada. Teste no checkpoint da Phase 3. |
| Muitos cards pedindo fotos ao mesmo tempo | Médio | `loading="lazy"`, lock de um download por vez no servidor, cache em disco e HTTP imutável. Download para no `FF D9` (~0,5 s por foto, em vez de 3–4 s). |
| Cards se afastam do horário em horas cheias de eventos | Baixo | Empurrão mínimo + zoom. O horário escrito no card é a referência. |
| Vazamento de ffmpeg/socket DVRIP | Alto | Já coberto em T-004 (`finally`, `call_on_close`, um stream por vez, testes de ciclo de vida, checagem com `pgrep`/`ss` validada). Repetir nos checkpoints. |
| Limite de sessões na câmera (stream + foto + listagem) | Baixo | Spike: 2 sessões ok. Stream 1 por vez e foto 1 por vez. Listagem em cache. |
| `index.html` cresce muito | Baixo | Blocos de funções nomeadas e comentados. Extrair para `static/` fica fora do escopo (perguntar se incomodar). |

## Open Questions

Nenhuma.
