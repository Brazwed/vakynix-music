import time

import nextcord
from nextcord.ext import commands

from mae.cogs.music._shared import defer, dispatcher_for, friendly_music_error, interaction_ids, publish_music_state_changed, send_music_embed, send_text, voice_channel_id
from mae.cogs.music.embeds import error_embed, leave_embed, loop_embed, pause_embed, reconnect_embed, resume_embed, skip_embed, stop_embed
from mae.music.dispatcher import MusicDispatchError


class MusicControls(commands.Cog):
    _SKIP_COOLDOWN_SECONDS = 2.0

    def __init__(self, bot):
        self.bot = bot
        self._last_skip_time: dict[int, float] = {}

    def _extract_track_info(self, body: dict) -> tuple[str | None, str | None, str | None]:
        meta = body.get("track_meta") or body.get("skipped_to") or body.get("track") or {}
        if not isinstance(meta, dict):
            return None, None, None
        title = meta.get("title")
        author = meta.get("author")
        thumbnail = meta.get("artworkUrl") or meta.get("thumbnail")
        return title, author, thumbnail

    async def _control(self, interaction: nextcord.Interaction, action: str, extra: dict | None = None):
        try:
            guild_id, user_id = interaction_ids(interaction)
        except RuntimeError:
            return await send_text(interaction, "Use este comando dentro de um servidor.", ephemeral=True)
        channel_id = voice_channel_id(interaction)
        if channel_id is None:
            return await send_text(interaction, "Entre em um canal de voz primeiro.", ephemeral=True)
        await defer(interaction, ephemeral=True)
        try:
            result = await dispatcher_for(self.bot).control(
                action=action,
                guild_id=guild_id,
                channel_id=channel_id,
                user_id=user_id,
                extra=extra,
            )
        except MusicDispatchError as exc:
            return await send_music_embed(
                interaction,
                error_embed(interaction, message=friendly_music_error(exc)),
            )
        publish_music_state_changed(self.bot, guild_id, action=action)
        body = result.body if hasattr(result, "body") else {}
        title, author, thumbnail = self._extract_track_info(body)
        if action == "skip":
            error = body.get("error") if isinstance(body, dict) else None
            if error:
                await send_music_embed(interaction, error_embed(interaction, message=f"Skip falhou: {error}"))
            elif title:
                await send_music_embed(interaction, skip_embed(interaction, next_title=title, next_author=author, thumbnail=thumbnail))
            else:
                await send_music_embed(interaction, skip_embed(interaction, queue_empty=True))
        elif action == "pause":
            nothing_playing = body.get("nothing_playing", False)
            was_paused = body.get("was_paused", False)
            await send_music_embed(interaction, pause_embed(interaction, title=title, author=author, thumbnail=thumbnail, was_paused=was_paused, nothing_playing=nothing_playing))
        elif action == "resume":
            nothing_playing = body.get("nothing_playing", False)
            was_paused = body.get("was_paused", True)
            await send_music_embed(interaction, resume_embed(interaction, title=title, author=author, thumbnail=thumbnail, was_paused=was_paused, nothing_playing=nothing_playing))
        elif action == "leave":
            queue_cleared = body.get("queue_cleared", 0)
            current_title = body.get("current_title")
            await send_music_embed(interaction, leave_embed(interaction, queue_cleared=queue_cleared, current_title=current_title))
        elif action == "reconnect":
            reconnected = body.get("reconnected", False)
            track_info = body.get("track") or {}
            r_title = track_info.get("title") if isinstance(track_info, dict) else None
            reason = body.get("reason")
            await send_music_embed(interaction, reconnect_embed(interaction, reconnected=reconnected, title=r_title, reason=reason))
        elif action == "stop":
            stopped_title = body.get("stopped_title")
            queue_cleared = body.get("queue_cleared", 0)
            await send_music_embed(interaction, stop_embed(interaction, stopped_title=stopped_title, queue_cleared=queue_cleared))
        elif action == "loop":
            mode = body.get("loop_mode", "off")
            track_title = body.get("track_title")
            await send_music_embed(interaction, loop_embed(interaction, mode=mode, track_title=track_title))

    @nextcord.slash_command(name="skip", description="Pula a faixa atual")
    async def skip(self, interaction: nextcord.Interaction):
        guild_id = interaction.guild_id
        if guild_id:
            now = time.monotonic()
            last = self._last_skip_time.get(guild_id, 0.0)
            if now - last < self._SKIP_COOLDOWN_SECONDS:
                return await send_text(interaction, f"Aguarde {self._SKIP_COOLDOWN_SECONDS - (now - last):.1f}s antes de pular novamente.", ephemeral=True)
            self._last_skip_time[guild_id] = now
        await self._control(interaction, "skip")

    @nextcord.slash_command(name="pause", description="Pausa a faixa atual")
    async def pause(self, interaction: nextcord.Interaction):
        await self._control(interaction, "pause")

    @nextcord.slash_command(name="resume", description="Retoma a faixa pausada")
    async def resume(self, interaction: nextcord.Interaction):
        await self._control(interaction, "resume")

    @nextcord.slash_command(name="leave", description="Faz o bot sair do canal de voz")
    async def leave(self, interaction: nextcord.Interaction):
        await self._control(interaction, "leave")

    @nextcord.slash_command(name="reconnect", description="Reconecta o bot e retoma a musica")
    async def reconnect(self, interaction: nextcord.Interaction):
        await self._control(interaction, "reconnect")

    @nextcord.slash_command(name="stop", description="Para a musica e limpa a fila sem sair da call")
    async def stop(self, interaction: nextcord.Interaction):
        await self._control(interaction, "stop")

    @nextcord.slash_command(name="loop", description="Alterna repeticao de faixa ou fila")
    async def loop(
        self,
        interaction: nextcord.Interaction,
        mode: str = nextcord.SlashOption(
            name="modo",
            description="Tipo de repeticao",
            required=True,
            choices={
                "Desativado": "off",
                "Repetir faixa": "track",
                "Repetir fila": "queue",
            },
        ),
    ):
        await self._control(interaction, "loop", extra={"mode": mode})


def setup(bot):
    bot.add_cog(MusicControls(bot))
