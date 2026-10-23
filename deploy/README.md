# Guia de Deploy em Produção (VPS)

Este diretório contém os recursos recomendados para implantar e operar o **VakynixMusic** em um servidor Linux (Ubuntu, Debian, etc.) utilizando **Docker Compose** e **systemd**.

---

## Arquitetura de Deploy

Toda a stack da aplicação roda via containers Docker orquestrados pelo `compose.yaml`:
- **PostgreSQL 16**: Banco de dados relacional com volume persistente (`postgres-data`).
- **Lavalink 4.2.2**: Servidor de áudio de alta performance.
- **yt-cipher**: Decifrador de assinaturas do YouTube com Player Variant `IAS`.
- **Bot Mãe (`mother`)**: Gerenciador de comandos slash do Discord e filas globais.
- **Bot Filhas (`child-miku`, etc.)**: Workers de voz dedicados.

Nenhuma porta de serviço (Postgres, Lavalink, cipher ou filhas) é exposta ao host ou à internet pública. Toda a comunicação ocorre pelas redes internas seguras do Docker.

---

## 1. Pré-requisitos na VPS

- **Linux x86_64 / arm64** (Ubuntu 22.04+, Debian 12+, etc.).
- **Docker Engine** (v24+) e plugin **Docker Compose** (v2+).
- **Git** e **bash**.

### Rotação de logs do Docker (Recomendado)
Para evitar que logs de containers preencham todo o disco da VPS, instale a política de rotação:

```sh
sudo cp deploy/docker/daemon.json.example /etc/docker/daemon.json
sudo systemctl restart docker
```

---

## 2. Instalação e Configuração

Clone o repositório no diretório de sua preferência (ex: `/opt/vakynix-music`):

```sh
sudo git clone https://github.com/Brazwed/vakynix-music.git /opt/vakynix-music
cd /opt/vakynix-music
```

Configure as credenciais e segredos locais:

```sh
cp .env.example .env
cp data/music_children.docker.example.json data/music_children.json
```

Edite o `.env` com suas credenciais reais:
- Tokens de bot Discord (`DISCORD_TOKEN`, `MIKU_DISCORD_TOKEN`, etc.).
- Senhas seguras (`POSTGRES_PASSWORD`, `LAVALINK_PASSWORD`, `YT_CIPHER_PASSWORD`). Dica: use `openssl rand -hex 32`.

Valide a configuração antes de iniciar:

```sh
sh scripts/validate-config.sh
```

---

## 3. Gerenciamento com systemd

Para que o bot inicie automaticamente com o sistema operacional e reinicie em caso de falha da máquina, utilize o serviço systemd fornecido:

1. Edite `deploy/systemd/vakynix-music.service` e confirme que `WorkingDirectory` aponta para o diretório correto (padrão: `/opt/vakynix-music`).
2. Copie a unit para o diretório de serviços do sistema:
   ```sh
   sudo cp deploy/systemd/vakynix-music.service /etc/systemd/system/
   sudo systemctl daemon-reload
   ```
3. Habilite o serviço para iniciar no boot e inicie-o agora:
   ```sh
   sudo systemctl enable --now vakynix-music
   ```

### Comandos de Operação via systemd:
- **Verificar status:** `sudo systemctl status vakynix-music`
- **Reiniciar toda a stack:** `sudo systemctl restart vakynix-music`
- **Parar toda a stack:** `sudo systemctl stop vakynix-music`

---

## 4. Monitoramento e Logs

Para acompanhar o funcionamento da aplicação em tempo real:

```sh
# Ver status de todos os containers
docker compose ps

# Logs em tempo real de toda a aplicação
docker compose logs -f

# Logs específicos de áudio (Lavalink + yt-cipher)
docker compose logs -f lavalink yt-cipher

# Logs dos bots Discord
docker compose logs -f mother child-miku
```

---

## 5. Rotina de Backup e Restauração do Banco de Dados

### Backup Automático
O script `deploy/scripts/backup-db.sh` gera cópias compactadas (`.sql.gz`) do banco de dados PostgreSQL sem interromper a execução dos containers e remove automaticamente backups com mais de 14 dias:

```sh
./deploy/scripts/backup-db.sh
```

#### Agendamento diário via cron
Abra o crontab do servidor (`sudo crontab -e`) e adicione:

```cron
# Backup diário às 03:00 da manhã
0 3 * * * /opt/vakynix-music/deploy/scripts/backup-db.sh >> /var/log/vakynix-backup.log 2>&1
```

### Restauração de Dados
Para restaurar um backup existente:

```sh
./deploy/scripts/restore-db.sh backups/vakynix_music_20261023_030000.sql.gz
```

---

## 6. Atualização em Produção

Para atualizar o bot para uma nova versão sem perder dados:

```sh
cd /opt/vakynix-music

# 1. Puxe as atualizações do Git
git pull origin main

# 2. Reconstrua as imagens atualizadas
docker compose build

# 3. Reinicie o serviço
sudo systemctl restart vakynix-music
```
