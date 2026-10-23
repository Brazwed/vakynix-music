import nextcord
from nextcord.ext import commands

from mae.cogs.music._shared import (
    defer,
    dispatcher_for,
    friendly_music_error,
    interaction_ids,
    allowed_by_rate_limit,
    music_target_channel_id,
    music_enabled,
    publish_music_state_changed,
    require_music_context,
    send_music_embed,
    send_text,
    voice_channel_id,
)
from mae.cogs.music.embeds import (
    error_embed,
    nothing_playing_embed,
    now_playing_embed,
    queue_list_embed,
    removed_embed,
    stopqueue_embed,
)
from mae.music.dispatcher import MusicDispatchError


MAX_QUEUE_DISPLAY_ITEMS = 10


class MusicQueue(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @nextcord.slash_command(name="queue", description="Mostra a fila de musica do canal de voz")
    async def queue(self, interaction: nextcord.Interaction):
        if not music_enabled():
            return await send_text(interaction, "Musica esta desativada neste bot.", ephemeral=True)
        try:
            guild_id, user_id = interaction_ids(interaction)
        except RuntimeError:
            return await send_text(interaction, "Use este comando dentro de um servidor.", ephemeral=True)
        await defer(interaction, ephemeral=True)
        if not allowed_by_rate_limit(self.bot, guild_id, user_id):
            return await send_text(interaction, "Rate limit de musica atingido. Tente novamente em instantes.")
        channel_id = await music_target_channel_id(guild_id, voice_channel_id(interaction))
        if channel_id is None:
            return await send_music_embed(
                interaction,
                queue_list_embed(interaction, lines=["Nada tocando neste servidor."], total=0),
            )
        try:
            result = await dispatcher_for(self.bot).queue_get(
                guild_id=guild_id,
                channel_id=channel_id,
                user_id=user_id,
            )
        except MusicDispatchError as exc:
            return await send_music_embed(
                interaction,
                error_embed(interaction, message=friendly_music_error(exc)),
            )
        body = result.body
        items = body.get("queue") or body.get("up_next") or []
        current = body.get("current")
        if current and not items:
            meta = current.get("track_meta") or {}
            title = meta.get("title") or current.get("track_url") or "Untitled"
            lines = [f"▶️ **Now Playing:** {title}", "Fila vazia."]
            return await send_music_embed(
                interaction,
                queue_list_embed(interaction, lines=lines, total=1),
            )
        if not items and not current:
            return await send_music_embed(
                interaction,
                queue_list_embed(interaction, lines=["Fila vazia."], total=0),
            )
        lines = []
        if current:
            meta = current.get("track_meta") or {}
            title = meta.get("title") or current.get("track_url") or "Untitled"
            lines.append(f"▶️ **Now Playing:** {title}")
        for display_position, item in enumerate(items[:MAX_QUEUE_DISPLAY_ITEMS], start=1):
            meta = item.get("track_meta") or {}
            title = meta.get("title") or item.get("track_url") or "Untitled"
            lines.append(f"`{display_position}.` {title}")
        total = int(body.get("length") or len(items))
        if current:
            total += 1
        overflow = max(total - len(lines), 0)
        await send_music_embed(
            interaction,
            queue_list_embed(interaction, lines=lines, total=total, overflow=overflow),
        )

    @nextcord.slash_command(name="remove", description="Remove uma faixa da fila por posicao")
    async def remove(
        self,
        interaction: nextcord.Interaction,
        position: int = nextcord.SlashOption(
            name="posicao",
            description="Posicao da faixa na fila (1 = primeira)",
            required=True,
            min_value=1,
        ),
    ):
        ctx = await require_music_context(self.bot, interaction, need_voice=True)
        if ctx is None:
            return
        guild_id, channel_id, user_id = ctx
        await defer(interaction, ephemeral=True)
        zero_indexed = position - 1
        try:
            result = await dispatcher_for(self.bot).queue_remove(
                guild_id=guild_id,
                channel_id=channel_id,
                user_id=user_id,
                position=zero_indexed,
            )
        except MusicDispatchError as exc:
            return await send_music_embed(
                interaction,
                error_embed(interaction, message=friendly_music_error(exc)),
            )
        body = result.body
        if not body.get("ok"):
            return await send_music_embed(
                interaction,
                error_embed(interaction, message="Falha ao remover faixa."),
            )
        remaining = body.get("remaining", 0)
        removed_title = body.get("removed_title")
        publish_music_state_changed(self.bot, guild_id, action="queue_remove")
        await send_music_embed(
            interaction,
            removed_embed(interaction, position=position, remaining=remaining, title=removed_title),
        )

    @nextcord.slash_command(name="stopqueue", description="Limpa toda a fila de musica (a faixa atual continua)")
    async def stopqueue(self, interaction: nextcord.Interaction):
        ctx = await require_music_context(self.bot, interaction, need_voice=True)
        if ctx is None:
            return
        guild_id, channel_id, user_id = ctx
        await defer(interaction, ephemeral=True)
        try:
            result = await dispatcher_for(self.bot).queue_clear(
                guild_id=guild_id,
                channel_id=channel_id,
                user_id=user_id,
            )
        except MusicDispatchError as exc:
            return await send_music_embed(
                interaction,
                error_embed(interaction, message=friendly_music_error(exc)),
            )
        body = result.body
        cleared = body.get("cleared", 0)
        publish_music_state_changed(self.bot, guild_id, action="queue_clear")
        await send_music_embed(
            interaction,
            stopqueue_embed(interaction, cleared=cleared),
        )

    # /nowplaying is public, like the rest of the music commands.
    @nextcord.slash_command(name="nowplaying", description="Mostra informacoes da faixa atual")
    async def nowplaying(self, interaction: nextcord.Interaction):
        await defer(interaction, ephemeral=True)
        ctx = await require_music_context(self.bot, interaction, need_voice=False)
        if ctx is None:
            return
        guild_id, channel_id, user_id = ctx
        try:
            result = await dispatcher_for(self.bot).nowplaying(
                guild_id=guild_id,
                channel_id=channel_id,
                user_id=user_id,
            )
        except MusicDispatchError as exc:
            return await send_music_embed(
                interaction,
                error_embed(interaction, message=friendly_music_error(exc)),
            )
        body = result.body
        # /nowplaying is intentionally public (read-only).
        # added_by carries the Discord user ID of who queued the track;
        # it is explicitly stripped here to prevent future accidental exposure.
        body.pop('added_by', None)
        if not body.get("playing"):
            return await send_music_embed(
                interaction,
                nothing_playing_embed(interaction),
            )
        meta = body.get("track_meta") or {}
        title = meta.get("title") or body.get("track_url") or "Untitled"
        author = meta.get("author") or ""
        pos_ms = body.get("position_ms", 0)
        duration_ms = (meta.get("length") if meta.get("length") is not None else meta.get("duration")) or 0
        paused = body.get("is_paused", False)
        queue_len = body.get("queue_length", 0)
        thumbnail = meta.get("thumbnail") or meta.get("artworkUrl") or None
        await send_music_embed(
            interaction,
            now_playing_embed(
                interaction,
                title=title,
                author=author,
                position_ms=pos_ms,
                duration_ms=duration_ms,
                is_paused=paused,
                queue_length=queue_len,
                thumbnail=thumbnail,
                loop_mode=body.get("loop_mode", "off"),
            ),
        )


def setup(bot):
    bot.add_cog(MusicQueue(bot))
