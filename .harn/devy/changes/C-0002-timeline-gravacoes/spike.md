# Spike C-0002: playback DVRIP da câmera (2026-12-03)

Script: `spike/spike_playback.py` (só leitura na câmera). Rodado desta máquina (LAN) contra a câmera X6E-WEQ, firmware V5.04, gravações de 2026-12-02. Saída bruta em `results.json` / `pause_results.json` no `--out` (fora do repo, não commitado).

Arquivos usados:

| | Início | Fim | Tipo |
|-|--------|-----|------|
| F  | 14:30:00 | 14:35:00 | `[R]` |
| F2 | 14:35:00 | 14:39:45 | `[R]` |
| F3 | 14:39:45 | 14:40:05 | `[M]` (movimento, 20 s) |

Listagem do dia: 363 arquivos, **1,98 s** para o `OPFileQuery` paginado, nenhum buraco > 2 s no dia.

## 1. Início no meio do arquivo

Pedido: `StartTime` = F + 150 s = **14:32:30**, `EndTime` = fim de F.

| PlayMode / Action | Claim | 1º byte | 1º I-frame | ts do 1º I-frame | P-frames antes |
|-------------------|-------|---------|------------|------------------|----------------|
| ByName / DownloadStart | Ret 100 | **0,44 s** | **0,90 s** | 14:32:32 (+2 s) | 34 |
| ByTime / DownloadStart | Ret 100 | 1,27 s | 1,68 s | 14:32:32 (+2 s) | 34 |
| ByName / Start | Ret 100 | — | — | — | — |
| ByTime / Start | Ret 100 | — | — | — | — |

- **A câmera busca sozinha.** Com `DownloadStart`, ela começa no meio do GOP anterior ao horário pedido (34 P-frames ≈ 2,8 s antes) e o primeiro I-frame vem logo depois.
- `Start` (playback em tempo real) manda a mídia em **msg 1422**, não em 1426, por isso o script não contou. Não é necessário: `DownloadStart` já busca e é mais rápido.

## 2. Header XM do I-frame

Exemplo: `000001fc 53 0c 20 44 80e7046b b5370200`

| Bytes | Valor | Significado |
|-------|-------|-------------|
| 0–3 | `00 00 01 FC` | marcador de I-frame |
| 4 | `0x53` | constante (tipo/codec), ignorar |
| 5 | `0x0C` = 12 | fps **nominal** (o real é 12,5, ver item 3) |
| 6–7 | `0x20`, `0x44` | **não** são largura/8 e altura/8 (o vídeo é 2304×2592). Ignorar |
| 8–11 | u32 LE | data/hora empacotada, **layout confirmado**: `year=(v>>26)+2000, month=(v>>22)&0xF, day=(v>>17)&0x1F, hour=(v>>12)&0x1F, min=(v>>6)&0x3F, sec=v&0x3F` |
| 12–15 | u32 LE | tamanho do payload |

O 1º I-frame de F tem ts 14:30:00 (= `BeginTime`, diferença 0 s) e o último tem 14:34:59 (`EndTime` − 1 s). Os timestamps são monotônicos e com resolução de 1 s.

## 3. GOP e fps real

- GOP fixo de **36 quadros** (2–3 s pelos timestamps de 1 s).
- F inteiro: **3750 quadros de vídeo** (105 I + 3645 P) em 300 s, ou seja, **12,5 fps reais**. Medido entre o 1º e o último I-frame: 3744 quadros em 299 s = 12,52.
- **O header diz 12.** Com `-r 12`, 5 min de gravação virariam 312,5 s de mídia: **12,5 s de deriva por arquivo**.

## 4. Vazão

Download completo de F: 51,15 MB em 57,2 s = **0,895 MB/s = 5,25x tempo real** (bitrate da gravação ≈ 1,36 Mbit/s, ~51 MB por 5 min). A velocidade 4x cabe, com pouca folga.

## 5. Atravessar arquivos

`ByTime` + `DownloadStart` de 14:34:40 até o fim de F2 **atravessa** a fronteira: I-frames seguem até 14:35:31 sem interrupção. (`ByTime`/`Start` de novo usa msg 1422.)

## 6. Duas sessões simultâneas

Funciona: A (F2) e B (F3, aberta 3 s depois) receberam Ret 100 e dados (A 11 MB em 12 s; B baixou o F3 inteiro, 3,2 MB).

## 7. Pausa sem ler o socket

Medido em F (arquivo de 5 min), pausando 3 s depois do início:

| Pausa | Resultado |
|-------|-----------|
| 15 s | Depois da pausa chegaram só +1,4 MB em ~50 s, e então `TimeoutError` no meio de um pacote. **Stream travou.** |
| 60 s | Retomou e baixou o arquivo inteiro (50,9 MB), fim normal. |

(As medições anteriores com pausa em F3 foram descartadas: F3 tem só 20 s, então o arquivo inteiro cabia no buffer.)

**Comportamento inconsistente:** deixar a câmera esperando não é confiável.

## Codec e remux

- `ffprobe`: **HEVC Main, 2304×2592** (as duas lentes empilhadas), yuv420p. O SPS declara `level_idc` 63 (nível 2.1), errado para essa resolução, mas é o que a câmera grava.
- String MSE derivada do SPS: **`hvc1.1.6.L63`** (constraint flags zeradas).
- Remux sem transcodificar (ffmpeg 4.2.7 local):
  - `-f hevc -r 12.5 -i pipe:0 -c copy -tag:v hvc1 -movflags frag_keyframe+empty_moov+default_base_moof -f mp4 pipe:1` gera `ftyp`, `moov` e um `moof`/`mdat` por GOP (~3 s, 1º `mdat` 362 KB). 756 quadros viram 60,48 s (12,5 fps ✓). 63 s de vídeo remuxados em **0,16 s** de CPU.
  - `-framerate 12.5` é ignorado (sai 12 fps). `-fflags +genpts` não muda nada. O bsf `setts` não existe no ffmpeg 4.2.
  - Aviso `Timestamps are unset in a packet` aparece em todas as variantes e é inofensivo. Usar `-loglevel error`.

## Decisões

1. **Playback:** `OPPlayBack` Claim + `DownloadStart`, `PlayMode: ByName` (1º byte mais rápido), ou seja, o próprio `XMEyeClient.download_recording` atual, só com `start` no meio do arquivo. **Não precisa de método novo** no `xmeye.py`. `ByTime` e `Start` descartados.
2. **Ponto de início:** pedir à câmera `StartTime = max(início do arquivo, start − 5 s)` e cortar no demux a partir do 1º I-frame com `ts ≥ start − 5 s`. Como a câmera começa no GOP anterior ao pedido e o GOP tem ~3 s, o 1º quadro entregue fica entre `start − 5 s` e `start`.
3. **Header:** usar só o timestamp (bytes 8–11) e o tamanho. Ignorar fps (12 nominal, errado) e os bytes 6–7.
4. **fps:** constante `RECORD_FPS = 12.5` no `-r` do ffmpeg, **nunca** o fps do header.
5. **Um arquivo por resposta de `/api/stream`**, em vez de um trecho contínuo inteiro. O dia todo é um trecho contínuo só (0 buracos), e um stream de horas acumularia a deriva entre 12,5 e o fps real. Cada arquivo começa com I-frame exatamente no `BeginTime`, então reancorar por arquivo zera a deriva. A resposta leva `X-Stream-Start` (1º I-frame) e **`X-Stream-End`** (`EndTime` do arquivo). O cliente pede o próximo com `start = X-Stream-End`. Se o corpo acabar antes (fim do buffered < `X-Stream-End` − 3 s), ele retoma do fim do buffered.
6. **A câmera nunca espera o cliente:** uma thread lê a câmera na velocidade máxima, demuxa e põe numa fila em memória. Outra thread escreve da fila no stdin do ffmpeg. O backpressure do navegador só trava o ffmpeg e a fila, nunca o socket DVRIP. Limite da fila: 96 MB (um arquivo tem ~51 MB). Se passar disso, encerra a conexão com a câmera e o cliente retoma do fim do buffered.
7. **Um stream ativo por vez:** abrir um `/api/stream` novo encerra o anterior (desconecta a câmera e mata o ffmpeg). A câmera aguenta 2 sessões, mas o app é de usuário único, e isso evita sessões órfãs quando a troca de horário é rápida. Efeito colateral aceito: dois aparelhos assistindo gravações ao mesmo tempo derrubam um ao outro.
8. **Cache da lista do dia:** 2 s de `OPFileQuery` comem 40% do orçamento de 5 s. Usar o cache sempre que o `start` pedido for anterior ao último `EndTime` já listado. Hoje só reconsulta quando o `start` passa disso (ou TTL de 10 min, para dias passados).
9. **`HEVC_CODEC = "hvc1.1.6.L63"`**, sujeito ao gate no celular. Se o celular recusar essa string e aceitar uma genérica (`hvc1.1.6.L153.B0` etc.), usar a genérica.
10. **Latência estimada até o 1º fragmento:** 0,44 s (1º byte) + ~0,5 s (até o I-frame) + ~0,6 s (próximo I-frame fecha o 1º fragmento, a 5x) ≈ **1,5–2 s** com o cache quente e ~4 s com o cache frio. Dentro dos 5 s.
11. **Eventos:** a câmera **marca movimento** (`[M]`, ex.: 14:39:45–14:40:05) e corta o arquivo regular no começo do evento. A régua colorida funciona sem consulta extra. Os arquivos não têm sempre 5 min.

## Gate (humano): APROVADO em 2026-12-03

No Chrome do Android do usuário:

- `MediaSource.isTypeSupported('video/mp4; codecs="hvc1.1.6.L63"')` deu `true`, e `canPlayType` deu `probably`.
- `<video src>` progressivo e MSE (`fetch` + `appendBuffer`) tocaram os dois, em **2304×2592**, com "stream completo anexado".

`HEVC_CODEC = "hvc1.1.6.L63"` fica valendo.
