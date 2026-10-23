# VakynixMusic — sistema de música

Subsistema de música do Vakynix, separado em bot mãe (comandos e orquestração), workers filhos (conexão com Discord e reprodução), Lavalink, yt-cipher e PostgreSQL.

## Instalação rápida com Docker

**Requisitos:** Docker Engine e Docker Compose v2 (comando `docker compose`). Os comandos abaixo são executados na raiz do repositório.

### 1. Preparar os arquivos locais

~~~sh
git clone https://github.com/Brazwed/vakynix-music.git
cd vakynix-music
cp .env.example .env
cp data/music_children.docker.example.json data/music_children.json
mkdir -p lavalink/.secrets
touch lavalink/.secrets/youtube-oauth.yml
chmod 600 .env
chmod 644 lavalink/.secrets/youtube-oauth.yml
~~~

### 2. Configurar os valores obrigatórios

Edite **.env** e configure:

- **DISCORD_TOKEN**: token do bot mãe.
- **POSTGRES_PASSWORD**: senha aleatória do PostgreSQL.
- **LAVALINK_PASSWORD**: senha aleatória do Lavalink.
- **FILHO_LAVALINK_PASSWORD**: deve ser **idêntica** a LAVALINK_PASSWORD.
- **YT_CIPHER_PASSWORD**: senha aleatória diferente das demais.
- **MIKU_DISCORD_TOKEN**: token do bot filho Miku.

Gere senhas hexadecimais seguras com `openssl rand -hex 32` e use valores diferentes para PostgreSQL, Lavalink, yt-cipher e o segredo HMAC da filha. O formato hexadecimal evita caracteres que precisariam de escape dentro da URL do PostgreSQL.

Depois, edite **data/music_children.json** e troque o campo **secret** por um segredo HMAC aleatório com pelo menos 32 caracteres. O exemplo Docker usa **host: "child-miku"** e porta **8002**; mantenha esses valores para a topologia padrão do Compose. O campo **discord_token_env** deve corresponder a uma variável definida em .env.

**APP_ID** e as credenciais Spotify são opcionais. O OAuth do YouTube também é opcional: se necessário, configure o refresh token localmente em **lavalink/.secrets/youtube-oauth.yml**; nunca o coloque no Git.

### 3. Validar e iniciar

~~~sh
sh scripts/validate-config.sh
docker compose --profile children up -d --build
~~~

O primeiro build baixa a imagem do yt-cipher a partir de uma revisão fixada do upstream e pode demorar. A configuração padrão inicia a mãe e uma filha (miku). PostgreSQL, Lavalink, yt-cipher e os workers usam redes privadas do Compose, sem portas publicadas no host; os containers mantêm saída de rede para Discord e serviços de áudio.

### 4. Verificar e consultar logs

~~~sh
docker compose ps
docker compose logs --tail=100 mother
docker compose logs --tail=100 child-miku
docker compose logs --tail=100 postgres lavalink yt-cipher
~~~

A mãe inicializa o schema de música no PostgreSQL. Aguarde o estado saudável do banco e do Lavalink e confira os logs antes de diagnosticar comandos Discord.

### Comandos de manutenção

~~~sh
# Acompanhar os logs
docker compose logs -f mother child-miku

# Reiniciar a aplicação sem apagar os dados
docker compose restart mother child-miku

# Atualizar/reconstruir as imagens e recriar os serviços
git pull
docker compose --profile children up -d --build

# Parar os serviços sem apagar os volumes
docker compose --profile children down
~~~

**Não use `docker compose down -v`** em uma instalação com dados que deseja preservar: isso remove volumes, incluindo o banco PostgreSQL. Antes de atualizar a infraestrutura de áudio em produção, registre as referências/digests das imagens e leia o [runbook do runtime Lavalink](./lavalink/README.md).

## Adicionar outras filhas

Cada filha precisa de um token Discord, um ID exclusivo, um segredo HMAC exclusivo e um serviço Compose que use a mesma imagem **vakynix-music:local**, mas execute **python filhas/main.py ID**. Adicione também a entrada correspondente em **data/music_children.json** e a variável de token em .env. Não reutilize segredos HMAC entre filhas.

O Compose inicial fornece **child-miku** como exemplo. Antes de declarar outras filhas, copie o serviço no **compose.yaml** alterando nome, argumento, porta e variável de token. Cada serviço filho deve permanecer apenas nas redes internas; não publique a porta HTTP da filha no host.

## Topologia de Configuração e Operação

A configuração e operação do VakynixMusic estão organizadas em camadas com responsabilidades bem definidas:

| Camada | Caminho | Finalidade |
| :--- | :--- | :--- |
| **Ambiente Global** | `.env` (a partir de `.env.example`) | Tokens do Discord, senhas mestras (Postgres, Lavalink, yt-cipher) e limites de CPU/memória. |
| **Topologia de Filhas** | `data/music_children.json` (a partir de `data/music_children.docker.example.json`) | Lista de workers filhos (ID, hostname interno, porta HTTP, segredo HMAC e variável de token). |
| **Runtime de Áudio** | `lavalink/application.yml` e `lavalink/.secrets/` | Configurações do servidor Spring Boot, fontes habilitadas, plugin YouTube e OAuth opcional. |
| **Orquestração** | `compose.yaml` e `Dockerfile` | Definição da stack completa de containers, redes privadas (`backend`, `audio`) e volumes persistentes. |
| **Validação (Dev/CI)** | `scripts/validate-config.sh` | Validação rápida de sintaxe, correspondência de senhas e integridade do Compose antes do início. |
| **Operação VPS** | `deploy/` | Recursos para produção: serviço systemd (`vakynix-music.service`), backup/restauração de banco e logs. |

## Segurança de Segredos

- **.env**: contém tokens e senhas locais; arquivo estritamente ignorado pelo Git (`chmod 600`).
- **data/music_children.json**: contém os segredos HMAC das filhas; ignorado pelo Git.
- **lavalink/.secrets/**: contém arquivos de segredos do Lavalink (como `youtube-oauth.yml`), com permissão de leitura para o container UID 322 (`chmod 644`).
- **ALLOW_INSECURE_CHILD_HTTP** e **ALLOW_NON_LOOPBACK_CHILD_LISTENER**: habilitados apenas nos containers da rede Docker interna. Nunca exponha portas de workers ou do banco para redes públicas.
- Nunca versione senhas, tokens reais ou backups de banco no Git.

## Estrutura do projeto

- **mae/**: bot Discord principal que recebe e despacha comandos slash de música.
- **filhas/**: worker universal de áudio; uma instância por bot filho conectado à voz.
- **shared/**: protocolo HMAC, regras de negócio, acesso ao banco PostgreSQL e utilitários.
- **data/**: arquivos de configuração e exemplos de topologia das filhas.
- **lavalink/**: configuração do servidor de áudio Lavalink e instruções do runtime.
- **deploy/**: guias e utilitários para deploy em produção em VPS Linux.
- **scripts/**: utilitários de validação e pré-voo para ambiente local e CI.
- **tests/**: suíte de testes unitários e de integração estática.

## Operação em Produção e VPS

Para implantar o projeto em uma VPS ou servidor dedicado com inicialização automática no boot via systemd, rotinas automatizadas de backup e gerenciamento de logs, consulte o [guia de deploy em produção](./deploy/README.md).

## Spotify e YouTube

Faixas individuais e álbuns do Spotify são resolvidos pela mãe e reproduzidos pelo Lavalink como buscas no YouTube; playlists do Spotify não são aceitas neste fluxo. Links de vídeo do YouTube reproduzem uma faixa única quando incluem o rádio automático desse vídeo (`list=RD<video-id>`). Playlists reais continuam sendo carregadas como fila.

## Dependências e atualizações

`requirements.txt` define versões mínimas e limites de compatibilidade, não um lockfile transitivo. Atualizações de dependências devem ser validadas com testes e playback real antes do deploy. A versão do plugin YouTube fica em `lavalink/application.yml`.

## Validação

A validação local de configuração verifica as variáveis essenciais, a correspondência das senhas e o JSON das filhas, depois executa `docker compose config --quiet`. Os testes unitários e verificações estáticas do projeto também são executados pelo GitHub Actions.

Uma configuração válida não prova login real no Discord, reprodução no YouTube, OAuth, reconexão em produção nem rollback real. Essas verificações dependem de um smoke test em ambiente de implantação.
