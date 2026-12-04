# cam-app

Interface web leve para câmera IP **iCSee / XM (X6E-WEQ)** — visualização ao vivo, controle da câmera (PTZ), snapshot e acesso às gravações do cartão SD, tudo pelo navegador e **sem as propagandas** do app oficial.

## Funcionalidades

- **Player único no topo** — fica fixo ao rolar e é compartilhado pelas abas: mostra o ao vivo por padrão e a gravação toca no mesmo lugar ("● Ao vivo" volta). Na aba **Ao vivo** aparecem as duas lentes (lado a lado em telas largas, empilhadas no celular em pé, sempre cabendo na altura da tela); na aba **Gravações**, uma lente por vez (⇅ troca) para sobrar espaço para a timeline, ou as duas lado a lado em tela larga. Toque numa lente para abri-la em tela cheia (em paisagem, se o celular deixar)
- **Ao vivo** — stream MJPEG a partir do RTSP da câmera, com botão de qualidade SD (substream, leve) / HD (stream principal reduzido, mais CPU no servidor). A captura só roda enquanto alguém está assistindo. Zoom digital independente por lente
- **Snapshot** — captura um quadro em JPEG (no ao vivo, da câmera; na gravação, do momento que está tocando, em resolução cheia no celular)
- **PTZ** — mover a câmera (pan/tilt) e zoom via ONVIF, com "segurar para mover"
- **Gravações** — timeline do dia, como no app iCSee:
  - régua vertical (recente em cima) com a gravação contínua e os eventos de movimento/alarme destacados; ‹ › e seletor de data para trocar de dia
  - cursor fixo com o horário: role e solte (ou toque num ponto) para tocar dali
  - ao lado, a fila de cards, como no iCSee: um por evento, com a **foto que a câmera tira no evento** (faixa verde-azulada), e um por arquivo da gravação contínua, com o **primeiro quadro do vídeo** (nas mesmas lentes do player: uma, trocando com ⇅, ou as duas lado a lado em tela larga), hora e duração; a fila anda junto com a régua, deixando ao lado do cursor o card do horário do cursor, e também pode ser arrastada. Tocar no card toca o evento
  - a reprodução começa em ~2 s de qualquer horário e segue sozinha de um arquivo para o outro, pulando buracos; no dia de hoje, espera as gravações novas. No celular, o HEVC da câmera é só reempacotado; no PC, o servidor converte para H.264 enquanto transmite
  - velocidade 1x/2x/4x, ±30 s, foto do momento e **⬇ Baixar** o arquivo em MP4 (H.264)
- **Login** — autenticação por sessão protegendo todas as rotas, com opção "Lembrar de mim" (30 dias)

## Requisitos

- Python 3.9+
- **ffmpeg** instalado e no `PATH` (necessário para tocar e baixar as gravações)
- Uma câmera iCSee/XM na mesma rede, com RTSP, ONVIF (porta 8899) e XMEye (porta 34567) acessíveis
- Para **tocar gravações** sem conversão, um navegador que decodifique **HEVC (H.265)** — testado no Chrome do Android. Nos outros (ex: Chrome/Firefox no PC), o servidor converte para H.264 720p enquanto transmite: toca só em 1x e pesa na CPU do servidor (ver Notas)

Instalar o ffmpeg (Ubuntu/Debian):

```bash
sudo apt install ffmpeg
```

## Como rodar localmente

```bash
# 1. Clonar / entrar no diretório
cd cam-app

# 2. Criar e ativar um ambiente virtual
python3 -m venv venv
source venv/bin/activate

# 3. Instalar as dependências
pip install -r requirements.txt

# 4. Configurar o ambiente
cp .env.example .env
# edite o .env com os dados da sua câmera e a senha de login

# 5. Subir o app
python app.py
```

Acesse **http://localhost:5000** (ou `http://<ip-da-maquina>:5000` de outro dispositivo na LAN). Faça login com o usuário/senha definidos no `.env`.

## Deploy em servidor (ex: Armbian)

O `deploy.sh` envia o app via `rsync` (incluindo o `.env` local), instala `ffmpeg`/`python3-venv` se faltarem, cria o `venv`, instala as dependências e registra o serviço systemd `cam-app` (sobe no boot e reinicia se cair).

```bash
DEPLOY_HOST=192.168.1.50 ./deploy.sh
# opcionais: DEPLOY_USER (padrão: usuário local), DEPLOY_DIR (padrão: /home/$DEPLOY_USER/cam-app)
```

Requer acesso SSH ao servidor e `rsync` instalado nos dois lados. O `sudo` pode pedir a senha do servidor. O `venv/`, o cache `recordings/` e a chave de sessão `.secret_key` do servidor são preservados entre deploys.

No servidor:

```bash
sudo systemctl status cam-app     # estado
journalctl -u cam-app -f          # logs
```

> Em Armbian **64 bits** (`uname -m` → `aarch64`) o `opencv-python-headless` instala via wheel pronto. Em 32 bits (`armv7l`) o pip tentaria compilar — nesse caso use `sudo apt install python3-opencv` e crie o venv com `--system-site-packages`.

## Configuração (`.env`)

| Variável        | Descrição                                                              | Padrão                  |
|-----------------|------------------------------------------------------------------------|-------------------------|
| `RTSP_URL`      | URL RTSP da câmera, com usuário e senha (ex: `rtsp://admin:senha@192.168.1.100:554/`) | — |
| `LIVE_RTSP_URL` | Stream do "Ao vivo"; recomendado o substream (ex: `rtsp://192.168.1.100:554/user=admin&password=senha&channel=1&stream=1.sdp`). O snapshot segue usando o `RTSP_URL` | `RTSP_URL` |
| `AUTH_USER`     | Usuário de login do app                                                | `admin`                 |
| `AUTH_PASSWORD` | Senha de login do app (obrigatória)                                    | — (vazia = login negado)|
| `SECRET_KEY`    | Chave secreta das sessões Flask (opcional)                             | gerada uma vez e salva em `.secret_key` |
| `PORT`          | Porta em que o app sobe                                                | `5000`                  |
| `JPEG_QUALITY`  | Qualidade do JPEG do stream/snapshot (0–100)                           | `80`                    |
| `ONVIF_PORT`    | Porta ONVIF da câmera (usada pelo PTZ)                                 | `8899`                  |
| `PTZ_SPEED`     | Velocidade do movimento PTZ (0–1)                                      | `0.5`                   |

> O usuário e a senha da **câmera** são lidos automaticamente do `RTSP_URL` e reaproveitados para ONVIF e XMEye.

## Login e sessões

- **"Lembrar de mim"** (desmarcado por padrão): marcado, o login dura **30 dias sem uso**. Cada acesso renova o prazo, então quem abre o app com frequência não precisa logar de novo, nem depois de fechar o navegador do celular. Desmarcado, a sessão termina quando o navegador fecha.
- **"Sair"** encerra a sessão na hora, naquele navegador.
- **Chave de sessão:** os cookies de login são assinados com a `SECRET_KEY`. Se ela não estiver no `.env`, o app gera uma no primeiro start e grava em `.secret_key` (permissão `0600`, fora do git e do rsync do deploy), para os logins sobreviverem a restarts e deploys.
- **Derrubar todas as sessões** (ex: celular perdido): no servidor, apague o `.secret_key` (ou troque a `SECRET_KEY` no `.env`) e reinicie o serviço:

  ```bash
  rm ~/cam-app/.secret_key && sudo systemctl restart cam-app
  ```

## Estrutura

| Arquivo               | Responsabilidade                                                         |
|-----------------------|--------------------------------------------------------------------------|
| `app.py`              | Servidor Flask — stream, snapshot, PTZ, API de gravações, playback, login |
| `xmeye.py`            | Cliente do protocolo XMEye (porta 34567) — busca e download de gravações |
| `onvif_ptz.py`        | Cliente ONVIF (porta 8899) — controle de pan/tilt/zoom                    |
| `templates/index.html`| UI com abas "Ao vivo" e "Gravações"                                       |
| `templates/login.html`| Tela de login                                                            |
| `deploy.sh`           | Deploy para servidor remoto via rsync + systemd                          |
| `deploy/`             | Template do serviço systemd e script de setup executado no servidor      |
| `recordings/`         | Cache dos MP4 baixados e, em `recordings/thumbs/`, das fotos de evento (pode ser apagado a qualquer momento) |
| `tests/`              | Testes (pytest): `pip install -r requirements-dev.txt && pytest -q`       |

## Notas

- O app roda em **HTTP puro** — adequado para uso na LAN. As credenciais e o cookie de sessão trafegam em claro: quem capturar o tráfego da rede pode copiar o cookie e usá-lo enquanto ele valer (até 30 dias com "Lembrar de mim"). Se for expor fora de casa, use um proxy reverso com HTTPS.
- Tocar uma gravação não grava nada em disco: o vídeo vem da câmera em streaming. Só um stream de gravação fica aberto por vez, então dois aparelhos assistindo gravações ao mesmo tempo derrubam um ao outro.
- **Gravação no PC** (navegador sem HEVC): o servidor decodifica o HEVC 2304×2592 da câmera e converte para H.264 640×720. Num Armbian com 8 núcleos Cortex-A53, converte a ~1,6x o tempo real usando quase todos os núcleos, por isso só 1x (2x/4x somem) e o ffmpeg roda com `nice`. No celular não há conversão.
- **⬇ Baixar** leva ~50 s na primeira vez para um arquivo de 5 min (download + transcode para H.264); depois é instantâneo, pelo cache em `recordings/`. Cada arquivo em cache ocupa ~27 MB.
- As **fotos dos cards** ficam em cache em `recordings/thumbs/`: as de evento (~2,5 MB por dia) e as da gravação contínua (~70 KB por arquivo de 5 min, até ~20 MB por dia se o dia inteiro for visto). As da gravação contínua o servidor gera baixando só o começo de cada arquivo e decodificando um quadro (~2–4 s por foto no Armbian). Só são pedidas as fotos dos cards que ficam na tela, duas por vez, a do card que apareceu por último primeiro, então na primeira vez elas aparecem aos poucos. O vídeo tem prioridade: enquanto ele começa, nenhuma foto nova usa a câmera. A câmera atende mal dois downloads ao mesmo tempo: com uma foto baixando junto, o vídeo cai à metade da velocidade, e às vezes a foto não vem (o card fica com 🎞 até a lista ser redesenhada).
- Apague `recordings/` quando quiser liberar espaço.
