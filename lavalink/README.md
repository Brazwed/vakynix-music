# Lavalink Runtime

O runtime de áudio do VakynixMusic é gerenciado pelo Docker Compose unificado na raiz do repositório (`compose.yaml`). Ele é composto por dois serviços integrados que operam exclusivamente dentro da rede interna privada `audio`:

1. **Lavalink**: servidor de áudio (Lavalink v4) responsável pelo streaming, decodificação e processamento de faixas.
2. **yt-cipher**: microserviço de decifração remota de assinaturas do YouTube (utilizando a variante de player `IAS`), necessário para contornar desafios recentes de playback do YouTube.

Para iniciar a stack completa, consulte o [README principal](../README.md):

```sh
sh scripts/validate-config.sh
docker compose --profile children up -d --build
```

---

## Arquitetura de Rede e Portas

- **Rede Privada (`audio`)**: O Lavalink escuta internamente na porta `2333` e o yt-cipher na porta `8001`.
- **Segurança**: As portas **não são publicadas no host** (`ports:`) por padrão. Apenas os containers autorizados (workers filhos e a própria rede interna de áudio) conseguem se comunicar com o Lavalink e o yt-cipher.
- Os workers filhos conectam-se ao Lavalink utilizando a URL interna `http://lavalink:2333`.

---

## Arquivos de Configuração

- **`.env` (na raiz)**:
  - `LAVALINK_PASSWORD`: senha mestre do Lavalink (deve ser idêntica a `FILHO_LAVALINK_PASSWORD`).
  - `YT_CIPHER_PASSWORD`: segredo compartilhado entre o plugin do YouTube no Lavalink e o container `yt-cipher` (deve ser diferente da senha do Lavalink).
  - Limites de recursos opcionais:
    - `LAVALINK_MEM_LIMIT` (padrão: `3g`) e `LAVALINK_CPUS` (padrão: `2.0`).
    - `YT_CIPHER_MEM_LIMIT` (padrão: `1g`) e `YT_CIPHER_CPUS` (padrão: `1.0`).
- **`lavalink/application.yml`**:
  - Configurações do servidor Spring Boot, fontes de áudio, filtros, plugin do YouTube e rotação de logs.
- **`lavalink/.secrets/youtube-oauth.yml`**:
  - Arquivo local opcional para credenciais OAuth do YouTube. Nunca versione este arquivo (ele é ignorado pelo Git).

---

## YouTube OAuth (Opcional)

A autenticação via OAuth é opcional, mas recomendada caso ocorram bloqueios temporários de IP pelo YouTube. Para configurar:

1. Crie o diretório `lavalink/.secrets/` (se ainda não existir):
   ```sh
   mkdir -p lavalink/.secrets
   ```
2. Crie o arquivo `lavalink/.secrets/youtube-oauth.yml` com a seguinte estrutura:
   ```yaml
   plugins:
     youtube:
       oauth:
         enabled: true
         refreshToken: "SEU_REFRESH_TOKEN_AQUI"
   ```
3. Defina as permissões corretas para que o usuário não-root do container Lavalink (UID `322`) consiga lê-lo:
   ```sh
   chmod 644 lavalink/.secrets/youtube-oauth.yml
   ```

O container carrega este arquivo via `SPRING_CONFIG_ADDITIONAL_LOCATION: optional:file:/opt/Lavalink/youtube-oauth.yml`. Se o arquivo não existir, o Lavalink inicia normalmente sem OAuth.

---

## Política de Versões Fixadas

Para garantir previsibilidade e evitar quebras súbitas na reprodução de mídia:

- **Lavalink**: fixado na tag oficial `4.2.2-alpine`.
- **Plugin YouTube (`dev.lavalink.youtube:youtube-plugin`)**: snapshot build `2be8e542d3f6f178e048dca565892684c2e40177` com suporte a spoofing dos clientes PlayStation TV e iOS.
- **yt-cipher**: construído a partir do commit upstream `1e1fd8e2f34ca90cf23545be72e46307bd3d3d2a` com `OVERRIDE_PLAYER_VARIANT=IAS`.

---

## Volumes Persistentes

O `compose.yaml` define volumes nomeados para o runtime de áudio:

- **`lavalink-logs`**: armazena os arquivos de log do Lavalink montados em `/opt/Lavalink/logs`. A rotação em `application.yml` mantém até 30 arquivos de no máximo 10 MB cada.
- **`lavalink-plugins`**: armazena os binários de plugins baixados no boot em `/opt/Lavalink/plugins`, evitando download redundante a cada reinicialização.

---

## Comandos Úteis e Operação Diária

### Iniciar ou reiniciar apenas a stack de áudio
```sh
docker compose up -d lavalink yt-cipher
```

### Reconstruir o cipher e recriar o runtime de áudio
```sh
docker compose build yt-cipher
docker compose up -d --force-recreate lavalink yt-cipher
```

### Visualizar status e logs
```sh
# Verificar se os containers estão saudáveis (healthy)
docker compose ps lavalink yt-cipher

# Acompanhar logs em tempo real
docker compose logs -f lavalink yt-cipher
```

### Procedimento de Rollback em Produção
Se uma atualização do repositório ou de plugins causar falha na reprodução:

1. Pare as requisições pausando a mãe e filhas: `docker compose stop mother child-miku`
2. Volte o repositório ao commit estável anterior via Git.
3. Reconstrua e recrie os serviços:
   ```sh
   docker compose up -d --force-recreate lavalink yt-cipher
   ```
4. Aguarde o healthcheck do Lavalink passar (`healthy`) e reinicie os bots.
5. **Atenção:** Nunca execute `docker compose down -v`, pois isso destruiria o volume do banco de dados `postgres-data`.
