import nextcord
from nextcord.ext import commands

from mae.cogs.music._shared import (
    allowed_by_rate_limit,
    defer,
    dispatcher_for,
    friendly_music_error,
    interaction_ids,
    music_enabled,
    publish_music_state_changed,
    send_music_embed,
    send_text,
    voice_channel_id,
)
from shared.kernel.spotify_urls import is_spotify_playlist_url, is_spotify_url, is_valid_spotify_play_url
from mae.cogs.music.embeds import added_to_queue_embed, error_embed, playing_now_embed, playlist_now_embed, playlist_pending_embed, playlist_queued_embed
from mae.music.dispatcher import MusicDispatchError

_SPOTIFY_INVALID_MSG = (
    "URL do Spotify invalida. Use um link de faixa ou album "
    "(open.spotify.com ou spotify:track/album)."
)
_SPOTIFY_PLAYLIST_UNSUPPORTED_MSG = (
    "Playlists do Spotify nao sao suportadas. A API oficial bloqueia playlists "
    "publicas de terceiros para este bot. Use uma faixa ou album do Spotify."
)


class MusicPlay(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @nextcord.slash_command(name="play", description="Toca uma musica do YouTube ou Spotify")
    async def play(
        self,
        interaction: nextcord.Interaction,
        query: str = nextcord.SlashOption(
            name="query",
            description="URL ou termo de busca do YouTube ou URL do Spotify",
            required=True,
        ),
    ):
        await defer(interaction, ephemeral=True)
        if not music_enabled():
            return await send_text(interaction, "Musica esta desativada neste bot.", ephemeral=True)
        try:
            guild_id, user_id = interaction_ids(interaction)
        except RuntimeError:
            return await send_text(interaction, "Use este comando dentro de um servidor.", ephemeral=True)
        channel_id = voice_channel_id(interaction)
        if channel_id is None:
            return await send_text(interaction, "Entre em um canal de voz primeiro.", ephemeral=True)
        if not allowed_by_rate_limit(self.bot, guild_id, user_id):
            return await send_text(interaction, "Rate limit de musica atingido. Tente novamente em instantes.")
        if is_spotify_playlist_url(query):
            return await send_music_embed(
                interaction,
                error_embed(interaction, message=_SPOTIFY_PLAYLIST_UNSUPPORTED_MSG),
            )
        if is_spotify_url(query) and not is_valid_spotify_play_url(query):
            return await send_music_embed(
                interaction,
                error_embed(interaction, message=_SPOTIFY_INVALID_MSG),
            )
        try:
            result = await dispatcher_for(self.bot).play(
                guild_id=guild_id,
                channel_id=channel_id,
                user_id=user_id,
                track_url=query,
            )
        except MusicDispatchError as exc:
            return await send_music_embed(
                interaction,
                error_embed(interaction, message=friendly_music_error(exc)),
            )
        track_info = result.body.get("track") or {}
        title = track_info.get("title") or query
        author = track_info.get("author") or ""
        thumbnail = track_info.get("artworkUrl") or track_info.get("thumbnail") or None
        source = "spotify" if is_spotify_url(query) else None
        playlist_info = result.body.get("playlist")
        playlist_pending = result.body.get("playlist_pending")
        playlist_warning = result.body.get("playlist_warning", "A playlist nao pode ser carregada. Apenas a primeira faixa esta tocando.")
        action = result.body.get("_action", "play")
        publish_music_state_changed(self.bot, guild_id, action=action)
        if playlist_pending and not playlist_info:
            await send_music_embed(
                interaction,
                playlist_pending_embed(
                    interaction, warning=playlist_warning,
                    title=title, author=author, thumbnail=thumbnail,
                ),
            )
        elif playlist_info:
            p_name = playlist_info.get("name") or "Playlist"
            p_total = playlist_info.get("total", 0)
            if action == "play":
                await send_music_embed(
                    interaction,
                    playlist_now_embed(
                        interaction, playlist_name=p_name,
                        track_title=title, track_author=author,
                        total_tracks=p_total, thumbnail=thumbnail,
                        source=source,
                    ),
                )
            else:
                position = result.body.get("position", "?")
                await send_music_embed(
                    interaction,
                    playlist_queued_embed(
                        interaction, playlist_name=p_name,
                        total_tracks=p_total, position=position,
                        thumbnail=thumbnail,
                        source=source,
                    ),
                )
        elif action == "queue_add":
            position = result.body.get("position", "?")
            await send_music_embed(
                interaction,
                added_to_queue_embed(
                    interaction, title=title, position=position,
                    author=author, thumbnail=thumbnail,
                    source=source,
                ),
            )
        else:
            await send_music_embed(
                interaction,
                playing_now_embed(
                    interaction, title=title,
                    author=author, thumbnail=thumbnail,
                    source=source,
                ),
            )


def setup(bot):
    bot.add_cog(MusicPlay(bot))
