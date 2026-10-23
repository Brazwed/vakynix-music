from __future__ import annotations

import asyncio
import os
from typing import Any, TYPE_CHECKING

from mae.music.dispatcher import MusicDispatcher
from mae.music.rate_limit import SlidingWindowLimiter
from shared.kernel.database import get_music_session, get_music_session_for_guild
from shared.utils.interaction import defer, send_text, send_music_embed  # noqa: F401

if TYPE_CHECKING:
    import nextcord


def _publish_music_event(bot: Any, guild_id: int, event_type: str, **extra: Any) -> None:
    bridge = getattr(bot, "bridge", None)
    if bridge is None:
        return
    event = {
        "type": event_type,
        "guildId": str(guild_id),
        **{k: v for k, v in extra.items() if v is not None},
    }
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(bridge.publish(event))
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() and t.exception() else None)


def publish_music_state_changed(bot: Any, guild_id: int, *, action: str | None = None) -> None:
    _publish_music_event(bot, guild_id, "music_state_changed", action=action)


def music_enabled() -> bool:
    return os.getenv("MUSIC_ENABLED", "true").strip().lower() not in {"0", "false", "no", "off"}


def friendly_music_error(exc: Exception) -> str:
    text = str(exc)
    lowered = text.lower()
    if "todos os players" in lowered or "nenhuma filha" in lowered:
        return "Todos os players de musica estao ocupados. Tente novamente em instantes."
    if "nenhuma sessao" in lowered:
        return "Nada tocando neste servidor."
    if "ja existe uma sessao de musica ativa" in lowered:
        return "Ja estou tocando em outro canal de voz. Entre nesse canal para controlar a musica."
    if "fila cheia" in lowered:
        return "A fila esta cheia. Remova algumas musicas ou espere a fila andar."
    if "faixa excede duracao maxima" in lowered:
        return text
    if "lavalink nao encontrou faixa" in lowered:
        return "Nao foi possivel reproduzir esse item. O Lavalink nao encontrou a faixa."
    if (
        "link do spotify nao foi encontrado" in lowered
        or "spotify limitou temporariamente" in lowered
        or "spotify demorou para responder" in lowered
    ):
        return text
    if "spotify" in lowered:
        return "Nao foi possivel resolver esse link do Spotify. Verifique o link e tente novamente."
    return "Ocorreu um erro ao processar sua solicitacao. Tente novamente em instantes."


def voice_channel_id(interaction: nextcord.Interaction) -> int | None:
    user = getattr(interaction, "user", None) or getattr(interaction, "author", None)
    voice = getattr(user, "voice", None)
    channel = getattr(voice, "channel", None)
    cid = getattr(channel, "id", None)
    return int(cid) if cid is not None else None


async def music_target_channel_id(guild_id: int, fallback_channel_id: int | None = None) -> int | None:
    if fallback_channel_id is not None:
        try:
            own = await get_music_session(guild_id, fallback_channel_id)
            if own:
                return int(own["channel_id"])
        except Exception:
            pass
    try:
        active = await get_music_session_for_guild(guild_id)
    except Exception:
        return fallback_channel_id
    if active:
        return int(active["channel_id"])
    return fallback_channel_id


async def active_call_error(
    interaction: nextcord.Interaction,
    guild_id: int,
    channel_id: int,
) -> str | None:
    try:
        if await get_music_session(guild_id, channel_id):
            return None
        active = await get_music_session_for_guild(guild_id)
    except Exception:
        return None
    if not active:
        return None
    active_channel_id = int(active["channel_id"])
    if active_channel_id == int(channel_id):
        return None
    guild = getattr(interaction, "guild", None)
    channel = guild.get_channel(active_channel_id) if guild is not None and hasattr(guild, "get_channel") else None
    name = getattr(channel, "name", None) or str(active_channel_id)
    return f"Ja existe uma sessao de musica ativa em outro canal de voz ({name}). Entre nesse canal para controlar a musica."


def interaction_ids(interaction: nextcord.Interaction) -> tuple[int, int]:
    guild = getattr(interaction, "guild", None)
    user = getattr(interaction, "user", None) or getattr(interaction, "author", None)
    guild_id = getattr(guild, "id", None)
    user_id = getattr(user, "id", None)
    if guild_id is None or user_id is None:
        raise RuntimeError("comando de musica precisa de guild e usuario")
    return int(guild_id), int(user_id)


async def require_music_context(
    bot: Any,
    interaction: nextcord.Interaction,
    *,
    need_voice: bool = True,
) -> tuple[int, int, int] | None:
    """Validate music command prerequisites. Returns (guild_id, channel_id, user_id) or None on error (sends response)."""
    if not music_enabled():
        await send_text(interaction, "Musica esta desativada neste bot.", ephemeral=True)
        return None
    try:
        guild_id, user_id = interaction_ids(interaction)
    except RuntimeError:
        await send_text(interaction, "Use este comando dentro de um servidor.", ephemeral=True)
        return None
    if need_voice:
        channel_id = voice_channel_id(interaction)
        if channel_id is None:
            await send_text(interaction, "Entre em um canal de voz primeiro.", ephemeral=True)
            return None
    else:
        channel_id = await music_target_channel_id(guild_id, voice_channel_id(interaction))
        if channel_id is None:
            await send_text(interaction, "Nada tocando neste servidor.", ephemeral=True)
            return None
    if not allowed_by_rate_limit(bot, guild_id, user_id):
        await send_text(interaction, "Rate limit de musica atingido. Tente novamente em instantes.")
        return None
    return guild_id, channel_id, user_id


def dispatcher_for(bot: Any) -> MusicDispatcher:
    existing = getattr(bot, "music_dispatcher", None)
    if existing is not None:
        return existing
    session = getattr(bot, "http_session", None)
    if session is None:
        raise RuntimeError("http_session do bot nao inicializada")
    dispatcher = MusicDispatcher.from_env(session)
    bot.music_dispatcher = dispatcher
    return dispatcher


def _limiters_for(bot: Any) -> tuple[SlidingWindowLimiter, SlidingWindowLimiter]:
    user_limiter = getattr(bot, "music_user_limiter", None)
    guild_limiter = getattr(bot, "music_guild_limiter", None)
    if user_limiter is None:
        user_limiter = SlidingWindowLimiter(
            limit=int(os.getenv("MUSIC_RATE_LIMIT_USER_PER_MIN", "5")),
            window_seconds=60,
        )
        bot.music_user_limiter = user_limiter
    if guild_limiter is None:
        guild_limiter = SlidingWindowLimiter(
            limit=int(os.getenv("MUSIC_RATE_LIMIT_GUILD_PER_MIN", "30")),
            window_seconds=60,
        )
        bot.music_guild_limiter = guild_limiter
    return user_limiter, guild_limiter


def allowed_by_rate_limit(bot: Any, guild_id: int, user_id: int) -> bool:
    user_limiter, guild_limiter = _limiters_for(bot)
    user_key = str(user_id)
    guild_key = str(guild_id)
    if not user_limiter.can_allow(user_key) or not guild_limiter.can_allow(guild_key):
        return False
    return user_limiter.allow(user_key) and guild_limiter.allow(guild_key)
