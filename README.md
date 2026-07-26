# Bot Mae e Filhas: Musica

Extracao independente do sistema de musica do Vakynix. Este diretorio nao contem
cogs de moderacao, filtros, IA, painel ou configuracao original com segredos.

## Estrutura

- `mae/`: bot Discord que registra `/play`, `/skip`, `/pause`, `/resume`,
  `/leave`, `/reconnect`, `/stop`, `/loop`, `/queue`, `/remove`, `/stopqueue`
  e `/nowplaying`.
- `filhas/`: worker universal. Execute uma instancia para cada bot de musica.
- `shared/`: protocolo HMAC, configuracao de filhas, banco PostgreSQL e helpers.
- `data/music_children.example.json`: modelo sem tokens ou segredos.
- `lavalink/`: Docker Compose do Lavalink, yt-cipher e plugins de audio.

## Preparacao

1. Crie um ambiente Python 3.11+ e instale `pip install -r requirements.txt`.
2. Crie `.env` a partir de `.env.example`, preencha apenas os valores locais e
   restrinja o acesso com `chmod 600 .env lavalink/.env`.
3. Crie `data/music_children.json` a partir do exemplo e substitua o valor de
   `secret` por um segredo HMAC aleatorio, unico e com pelo menos 32 caracteres
   para cada filha. Configure os tokens das filhas no ambiente usando os nomes
   em `discord_token_env`.
4. Inicie o runtime isolado em `lavalink/`, incluindo PostgreSQL na porta local
   `5433`. Configure `DATABASE_URL` da mae para esse banco, por exemplo
   `postgresql://vakynix_music:<senha>@127.0.0.1:5433/vakynix_music`.
5. Inicie a mae primeiro: `python mae/main.py`. Ela cria ou atualiza o schema
   de musica antes de qualquer worker registrar health.
6. Inicie uma filha por vez, por exemplo: `python filhas/main.py miku`.

## Audio Runtime

Antes das filhas, suba o runtime isolado em `lavalink/` conforme o
[`README`](./lavalink/README.md). O compose mantem Lavalink e yt-cipher em
loopback, e os workers usam `FILHO_LAVALINK_HOST=127.0.0.1` e porta `2333`.

## VPS Logs

Os templates de systemd e a politica de retenção estão em
[`deploy/LOGGING.md`](./deploy/LOGGING.md). Eles são exemplos para revisão antes
de qualquer instalação na VPS; não alteram serviços em execução.

O schema criado pela mae contem somente `music_sessions`, `music_queue` e
`music_health`, com migrations idempotentes para as versoes anteriores dessas
tabelas. Execute-o contra um banco destinado ao sistema de musica.

## Comandos Publicos

Todos os comandos de musica sao publicos para membros do servidor. Os comandos
continuam exigindo um canal de voz quando aplicavel e usam rate limits por
usuario e servidor para reduzir spam.

## Spotify

Faixas individuais e albuns do Spotify sao resolvidos pela mae e reproduzidos
pelo Lavalink como buscas no YouTube. A API oficial do Spotify bloqueia o
acesso a playlists publicas de terceiros neste fluxo, portanto playlists nao
sao aceitas. A fila pode misturar faixas Spotify e YouTube normalmente.

## YouTube

Links de video do YouTube reproduzem uma faixa unica quando o site inclui o
radio automatico desse mesmo video (`list=RD<video-id>`). Playlists (`list=PL`)
e mixes reais continuam sendo carregados como fila. Tambem e possivel usar uma
URL explicita `youtube.com/playlist?list=...`.
