# Lavalink Runtime

O runtime de áudio é parte do Compose unificado na raiz do repositório. Para uma instalação nova, siga o [quickstart principal](../README.md) e execute os comandos na raiz do projeto:

~~~sh
sh scripts/validate-config.sh
docker compose --profile children up -d --build
~~~

O Compose raiz executa PostgreSQL, Lavalink, yt-cipher, o bot mãe e uma filha de exemplo. As redes são internas e as portas dos serviços não são publicadas no host.

## Arquivos de configuração

- **.env** na raiz: tokens Discord, senhas, credenciais Spotify opcionais e limites de recursos.
- **lavalink/application.yml**: fontes, filtros, plugin do YouTube, remote cipher e logging.
- **lavalink/.secrets/youtube-oauth.yml**: arquivo local opcional para OAuth do YouTube. Não versione este arquivo.
- **lavalink/.env** e **lavalink/docker-compose.yml**: configuração do Compose antigo/isolado, mantida para compatibilidade com execuções diretas no host. O fluxo padrão e recomendado usa o Compose da raiz.

O valor de **FILHO_LAVALINK_PASSWORD** precisa corresponder a **LAVALINK_PASSWORD**. **YT_CIPHER_PASSWORD** deve ser um segredo diferente. Gere valores seguros, por exemplo com `openssl rand -hex 32`.

## OAuth do YouTube

OAuth é opcional. Se necessário, configure o refresh token no arquivo local **lavalink/.secrets/youtube-oauth.yml**, usando o caminho YAML `plugins.youtube.oauth.refreshToken`. O arquivo deve ter permissão de leitura (`chmod 644`) para que o usuário não-root do container Lavalink (UID 322) consiga lê-lo. O container carrega esse arquivo como configuração Spring adicional opcional (`SPRING_CONFIG_ADDITIONAL_LOCATION`).

## Política de versões fixadas

- **Lavalink**: fixado na tag `4.2.2-alpine`.
- **YouTube Source plugin**: utiliza a build snapshot `2be8e542d3f6f178e048dca565892684c2e40177` (necessária para compatibilidade com as alterações recentes do YouTube, User-Agent de TV PlayStation e cliente iOS).
- **yt-cipher**: contexto de build fixado no commit upstream `1e1fd8e2f34ca90cf23545be72e46307bd3d3d2a`, executando com `OVERRIDE_PLAYER_VARIANT=IAS`.
- **PostgreSQL**: `postgres:16-alpine`.

## Procedimento de rollback em produção

Antes de uma atualização em produção, registre o commit Git implantado e as referências/digests exatos das imagens em execução.

Se houver regressão na reprodução de áudio:

1. Pare a mãe e as filhas para interromper o envio de requisições de áudio.
2. Restaure o último commit/configuração conhecido como estável.
3. Recrie os serviços de áudio com a configuração restaurada:
   `docker compose up -d --force-recreate lavalink yt-cipher`.
4. Aguarde o healthcheck do Lavalink passar (`healthy`), inicie a mãe e um worker filho, e teste a reprodução de uma faixa curta no Discord.
5. **Nunca execute `docker compose down -v`** nem remova o volume `postgres-data`, para preservar o banco de dados e o histórico de sessões e filas.

## Logs e diagnóstico

Na raiz do projeto:

~~~sh
docker compose ps
docker compose logs --tail=100 postgres lavalink yt-cipher
docker compose logs --tail=100 mother child-miku
~~~

O healthcheck do PostgreSQL usa `pg_isready`. O healthcheck do Lavalink consulta o endpoint `/v4/info` com o header `Authorization`. Se o Lavalink não ficar saudável, consulte seus logs e os do yt-cipher.
