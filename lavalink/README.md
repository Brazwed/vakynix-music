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
- **lavalink/.secrets/youtube-oauth.yml**: arquivo local opcional para OAuth do YouTube. Ele não é versionado.
- **lavalink/.env** e **lavalink/docker-compose.yml**: configuração do Compose antigo/isolado, mantida temporariamente para compatibilidade com instalações existentes. Não misture os dois fluxos; o fluxo recomendado usa somente o Compose da raiz.

O valor de **FILHO_LAVALINK_PASSWORD** precisa corresponder a **LAVALINK_PASSWORD**. **YT_CIPHER_PASSWORD** deve ser um segredo diferente. Gere valores seguros, por exemplo com **openssl rand -hex 32**.

## OAuth do YouTube

OAuth é opcional. Se necessário, configure o refresh token no arquivo local **lavalink/.secrets/youtube-oauth.yml**, usando o caminho YAML **plugins.youtube.oauth.refreshToken**. Não compartilhe nem versione esse arquivo. O container Lavalink carrega esse arquivo como configuração Spring adicional opcional.

## Logs e diagnóstico

Na raiz do projeto:

~~~sh
docker compose ps
docker compose logs --tail=100 postgres lavalink yt-cipher
docker compose logs --tail=100 mother child-miku
~~~

O healthcheck do PostgreSQL usa pg_isready. O healthcheck do Lavalink consulta o endpoint v4/info com a senha de autorização. Se o Lavalink não ficar saudável, consulte primeiro seus logs e os do yt-cipher.

## Dados e rollback

O banco usa o volume nomeado **postgres-data**. Parar ou recriar os serviços não remove o volume. **Não execute docker compose down -v** se precisar preservar o banco. Antes de atualizações de áudio em produção, registre as referências/digests das imagens em uso e siga o runbook de rollback descrito no histórico de manutenção do projeto.

A configuração válida e os healthchecks não comprovam reprodução real. Login Discord, busca e reprodução YouTube, playlists, OAuth e rollback ainda exigem validação em ambiente de implantação.
