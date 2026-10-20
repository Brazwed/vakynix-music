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

1. Use **Python 3.12 ou superior** e instale as dependencias com
   `python -m pip install -r requirements.txt`. Nextcord 3.2.x requer Python 3.12+.
2. Crie o arquivo raiz `.env` a partir de `.env.example`. Ele configura a mae,
   as filhas e as conexoes que os processos Python usam.
3. Crie `lavalink/.env` a partir de `lavalink/.env.example`. Esse arquivo separado
   configura o runtime Docker do Lavalink, yt-cipher e PostgreSQL; nao substitui o
   `.env` da raiz. Os arquivos de exemplo nao devem conter segredos reais.
4. Gere senhas distintas para `LAVALINK_PASSWORD` e `YT_CIPHER_PASSWORD`.
   Defina `FILHO_LAVALINK_PASSWORD` na raiz com o mesmo valor de `LAVALINK_PASSWORD`
   em `lavalink/.env`. O `YT_CIPHER_PASSWORD` e usado somente pelo runtime Lavalink.
5. Gere `lavalink/.secrets/postgres_password` no host de deploy, com permissao
   `600`. Use a mesma senha, URL-encoded se necessario, em `DATABASE_URL` na raiz.
   A URL deve apontar para `127.0.0.1:5433` quando os processos Python rodam no host.
6. Crie `data/music_children.json` a partir do exemplo e substitua o valor de
   `secret` por um segredo HMAC aleatorio, unico e com pelo menos 32 caracteres
   para cada filha. Configure os tokens das filhas no ambiente usando os nomes em
   `discord_token_env`.
7. Inicie o runtime em `lavalink/` conforme o
   [README do Lavalink](./lavalink/README.md), depois inicie a mae:
   `python mae/main.py`. A mae cria ou atualiza o schema antes de qualquer worker
   registrar health.
8. Inicie uma filha por vez, por exemplo: `python filhas/main.py miku`.

Restrinja os arquivos locais de ambiente e segredo com permissoes adequadas
(ex.: `chmod 600 .env lavalink/.env lavalink/.secrets/postgres_password`).
Nunca versione tokens, OAuth refresh tokens, senhas ou o arquivo
`data/music_children.json`.

## Audio Runtime

Antes das filhas, suba o runtime isolado em `lavalink/`. O Compose mantem Lavalink
e yt-cipher em loopback, e os workers usam `FILHO_LAVALINK_HOST=127.0.0.1` e
porta `2333`. Se Python for executado em outro container, `127.0.0.1` nao aponta
para o container Lavalink; a topologia de rede precisara ser configurada para isso.

## VPS Logs

Os templates de systemd e a politica de retencao estao em
[deploy/LOGGING.md](./deploy/LOGGING.md). Eles sao exemplos para revisao antes de
qualquer instalacao na VPS; nao alteram servicos em execucao.

O schema criado pela mae contem somente `music_sessions`, `music_queue` e
`music_health`, com migrations idempotentes para as versoes anteriores dessas
tabelas. Execute-o contra um banco destinado ao sistema de musica.

## Comandos Publicos

Todos os comandos de musica sao publicos para membros do servidor. Os comandos
continuam exigindo um canal de voz quando aplicavel e usam rate limits por
usuario e servidor para reduzir spam.

## Spotify

Faixas individuais e albuns do Spotify sao resolvidos pela mae e reproduzidos
pelo Lavalink como buscas no YouTube. A API oficial do Spotify bloqueia o acesso
a playlists publicas de terceiros neste fluxo, portanto playlists nao sao aceitas.
A fila pode misturar faixas Spotify e YouTube normalmente.

## YouTube

Links de video do YouTube reproduzem uma faixa unica quando o site inclui o
radio automatico desse mesmo video (`list=RD<video-id>`). Playlists (`list=PL`)
e mixes reais continuam sendo carregados como fila. Tambem e possivel usar uma
URL explicita `youtube.com/playlist?list=...`.

## Dependencias e atualizacoes

`requirements.txt` define versoes minimas e limites de compatibilidade, nao um
lockfile transitivo. Atualizacoes de dependencias devem ser validadas com testes
e playback real antes do deploy. A versao do plugin YouTube fica em
`lavalink/application.yml`; a versao da imagem Lavalink fica em
`lavalink/docker-compose.yml`.
