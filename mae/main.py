"""Bot mae exclusivo para comandos e orquestracao de musica."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT / "mae", ROOT / "shared"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import aiohttp
import nextcord
from dotenv import load_dotenv
from nextcord.ext import commands

from kernel.database import close_pool, get_pool, init_schema
from music.heartbeat_poller import start_poller_from_env
from utils.logger import setup_logger

load_dotenv(ROOT / ".env")

logger = setup_logger()
BOT_MODE = os.getenv("BOT_MODE", "prod")
MUSIC_EXTENSIONS = (
    "cogs.music.play",
    "cogs.music.controls",
    "cogs.music.queue",
)


def _int_from_env(name: str, default: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} deve ser um inteiro") from exc


class MusicMotherBot(commands.Bot):
    """Discord entrypoint that forwards music commands to child workers."""

    def __init__(self) -> None:
        intents = nextcord.Intents.default()
        intents.voice_states = True
        options = {
            "command_prefix": commands.when_mentioned,
            "intents": intents,
            "help_command": None,
        }
        app_id = _int_from_env("APP_ID")
        if app_id:
            options["application_id"] = app_id
        super().__init__(**options)
        self._dev_guild_id = _int_from_env("DEV_GUILD_ID")
        self.commands_synced = False
        self._command_sync_task: asyncio.Task | None = None

    async def on_ready(self) -> None:
        if self.commands_synced or (
            self._command_sync_task is not None
            and not self._command_sync_task.done()
        ):
            return
        logger.info("Bot mae de musica online: %s (%s)", self.user, self.user.id)
        self._command_sync_task = asyncio.create_task(
            self._sync_commands_until_success(),
            name="vakynix-music-command-sync",
        )

    async def _sync_commands_until_success(self) -> None:
        while not self.is_closed() and not self.commands_synced:
            try:
                if BOT_MODE == "dev" and self._dev_guild_id:
                    await self.register_new_application_commands(guild_id=self._dev_guild_id)
                    logger.info("Comandos de musica sincronizados no servidor de desenvolvimento")
                else:
                    await self.sync_all_application_commands()
                    logger.info("Comandos de musica sincronizados globalmente")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(
                    "Falha ao sincronizar comandos de musica; nova tentativa em 60s: %s",
                    exc,
                )
                await asyncio.sleep(60)
            else:
                self.commands_synced = True


async def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        logger.critical("DISCORD_TOKEN nao configurado")
        return

    try:
        bot = MusicMotherBot()
    except RuntimeError as exc:
        logger.critical("Configuracao invalida: %s", exc)
        return
    http_session: aiohttp.ClientSession | None = None
    music_poller = None
    pool_open = False
    try:
        pool = await get_pool()
        pool_open = True
        await init_schema(pool)
        logger.info("PostgreSQL conectado e schema de musica inicializado")

        http_session = aiohttp.ClientSession()
        bot.http_session = http_session
        for extension in MUSIC_EXTENSIONS:
            bot.load_extension(extension)
            logger.info("Cog de musica carregado: %s", extension)

        music_poller = start_poller_from_env()
        if music_poller is not None:
            bot.music_poller = music_poller
            music_poller.start()
        await bot.start(token)
    finally:
        sync_task = bot._command_sync_task
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("task de sincronizacao encerrou com erro: %s", exc)
        if music_poller is not None:
            await music_poller.stop()
        await bot.close()
        if http_session is not None:
            await http_session.close()
        if pool_open:
            await close_pool()
        logger.info("Bot mae de musica encerrado")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
