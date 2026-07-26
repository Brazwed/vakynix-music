from __future__ import annotations

import nextcord
from nextcord.utils import utcnow

MUSIC_COLOR = 0xA855F7
PLAY_COLOR = 0x22C55E
QUEUE_COLOR = 0x3B82F6
INFO_COLOR = 0x5865F2
ERROR_COLOR = 0xEF4444
CONTROL_COLOR = 0x3B82F6
PAUSE_COLOR = 0xFBBF24
IDLE_COLOR = 0x6B7280
BAR_LENGTH = 14


def _bot_avatar(interaction: nextcord.Interaction) -> str | None:
    client = getattr(interaction, "client", None)
    user = getattr(client, "user", None) if client else None
    avatar = getattr(user, "display_avatar", None) if user else None
    return getattr(avatar, "url", None)


def _guild_name(interaction: nextcord.Interaction) -> str:
    guild = getattr(interaction, "guild", None)
    return getattr(guild, "name", None) or "Vakynix"


def _progress_bar(current_ms: int, total_ms: int) -> str:
    if total_ms <= 0:
        return ""
    ratio = min(current_ms / total_ms, 1.0)
    pos = round(ratio * (BAR_LENGTH - 1))
    return "━" * pos + "●" + "─" * max(BAR_LENGTH - 1 - pos, 0)


def _fmt_ms(ms: int) -> str:
    seconds = ms // 1000
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def nothing_playing_embed(interaction: nextcord.Interaction) -> nextcord.Embed:
    embed = nextcord.Embed(color=IDLE_COLOR)
    embed.set_author(name="🎵 Now Playing", icon_url=_bot_avatar(interaction))
    embed.description = "Nothing playing right now.\nUse `/play` to start listening!"
    embed.set_footer(text=_guild_name(interaction))
    return embed


def now_playing_embed(
    interaction: nextcord.Interaction,
    *,
    title: str,
    author: str = "",
    position_ms: int = 0,
    duration_ms: int = 0,
    is_paused: bool = False,
    queue_length: int = 0,
    thumbnail: str | None = None,
    loop_mode: str = "off",
) -> nextcord.Embed:
    label = "⏸ Paused" if is_paused else "🎵 Now Playing"
    color = PAUSE_COLOR if is_paused else MUSIC_COLOR
    embed = nextcord.Embed(color=color)
    embed.set_author(name=label, icon_url=_bot_avatar(interaction))
    desc = f"**{title}**"
    if author:
        desc += f"\nby {author}"
    embed.description = desc
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    bar = _progress_bar(position_ms, duration_ms)
    pos_str = _fmt_ms(position_ms)
    dur_str = _fmt_ms(duration_ms) if duration_ms else "∞"
    if bar:
        embed.add_field(name="", value=f"`{bar}`\n{pos_str} / {dur_str}", inline=False)
    else:
        embed.add_field(name="⏱ Duration", value=f"{pos_str} / {dur_str}", inline=False)
    if queue_length > 0:
        embed.add_field(name="📋 Up Next", value=f"{queue_length} track(s)", inline=True)
    if is_paused:
        embed.add_field(name="⏸ Status", value="Paused", inline=True)
    if loop_mode != "off":
        icon = "🔂" if loop_mode == "track" else "🔁"
        label = "Loop Faixa" if loop_mode == "track" else "Loop Fila"
        embed.add_field(name=f"{icon} Loop", value=label, inline=True)
    embed.set_footer(text=_guild_name(interaction))
    embed.timestamp = utcnow()
    return embed


def playing_now_embed(
    interaction: nextcord.Interaction,
    *,
    title: str,
    author: str = "",
    thumbnail: str | None = None,
    duration_ms: int = 0,
    source: str | None = None,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=PLAY_COLOR)
    embed.set_author(name="🎵 Now Playing", icon_url=_bot_avatar(interaction))
    desc = f"**{title}**"
    if author:
        desc += f"\nby {author}"
    if source == "spotify":
        desc += "\n`via Spotify`"
    embed.description = desc
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    if duration_ms > 0:
        dur_str = _fmt_ms(duration_ms)
        embed.add_field(name="⏱ Duration", value=dur_str, inline=True)
    embed.set_footer(text=_guild_name(interaction))
    embed.timestamp = utcnow()
    return embed


def playlist_now_embed(
    interaction: nextcord.Interaction,
    *,
    playlist_name: str,
    track_title: str,
    track_author: str = "",
    total_tracks: int = 0,
    thumbnail: str | None = None,
    source: str | None = None,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=PLAY_COLOR)
    embed.set_author(name="🎵 Now Playing", icon_url=_bot_avatar(interaction))
    desc = f"**{playlist_name}**\n{total_tracks} track(s) loaded\n\nNow: **{track_title}**"
    if track_author:
        desc += f"\nby {track_author}"
    if source == "spotify":
        desc += "\n`via Spotify`"
    embed.description = desc
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    embed.set_footer(text=_guild_name(interaction))
    embed.timestamp = utcnow()
    return embed


def playlist_queued_embed(
    interaction: nextcord.Interaction,
    *,
    playlist_name: str,
    total_tracks: int = 0,
    position: int = 1,
    thumbnail: str | None = None,
    source: str | None = None,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=QUEUE_COLOR)
    embed.set_author(name="📋 Added to Queue", icon_url=_bot_avatar(interaction))
    desc = f"**{playlist_name}**\n{total_tracks} track(s) added\nPosition: **#{position}**"
    if source == "spotify":
        desc += "\n`via Spotify`"
    embed.description = desc
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    embed.set_footer(text=_guild_name(interaction))
    return embed


def added_to_queue_embed(
    interaction: nextcord.Interaction,
    *,
    title: str,
    position: int,
    author: str = "",
    thumbnail: str | None = None,
    source: str | None = None,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=QUEUE_COLOR)
    embed.set_author(name="📋 Added to Queue", icon_url=_bot_avatar(interaction))
    desc = f"**{title}**"
    if author:
        desc += f"\nby {author}"
    if source == "spotify":
        desc += "\n`via Spotify`"
    desc += f"\nPosition: **#{position}**"
    embed.description = desc
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    embed.set_footer(text=_guild_name(interaction))
    return embed


def queue_list_embed(
    interaction: nextcord.Interaction,
    *,
    lines: list[str],
    total: int,
    overflow: int = 0,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=INFO_COLOR)
    embed.set_author(name="📋 Queue", icon_url=_bot_avatar(interaction))
    desc = "\n".join(lines)
    if overflow > 0:
        desc += f"\n\n... and **{overflow}** more track(s)"
    embed.description = desc
    if total > 0:
        embed.add_field(name="📊 Total", value=f"{total} track(s)", inline=True)
    embed.set_footer(text=_guild_name(interaction))
    return embed


def skip_embed(interaction: nextcord.Interaction, *, next_title: str | None = None, next_author: str | None = None, thumbnail: str | None = None, queue_empty: bool = False) -> nextcord.Embed:
    embed = nextcord.Embed(color=CONTROL_COLOR)
    if queue_empty:
        embed.set_author(name="⏭️ Skipped", icon_url=_bot_avatar(interaction))
        embed.description = "Faixa pulada. Fila vazia, parando reproducao."
    elif next_title:
        embed.set_author(name="⏭️ Skipped", icon_url=_bot_avatar(interaction))
        desc = f"**{next_title}**"
        if next_author:
            desc += f"\nby {next_author}"
        embed.description = desc
        if thumbnail:
            embed.set_thumbnail(url=thumbnail)
    else:
        embed.set_author(name="⏭️ Skipped", icon_url=_bot_avatar(interaction))
    embed.set_footer(text=_guild_name(interaction))
    return embed


def pause_embed(interaction: nextcord.Interaction, *, title: str | None = None, author: str | None = None, thumbnail: str | None = None, was_paused: bool = False, nothing_playing: bool = False) -> nextcord.Embed:
    embed = nextcord.Embed(color=PAUSE_COLOR)
    if nothing_playing:
        embed.set_author(name="⏸️ Pause", icon_url=_bot_avatar(interaction))
        embed.description = "Nada esta tocando."
    elif was_paused:
        embed.set_author(name="⏸️ Already Paused", icon_url=_bot_avatar(interaction))
        if title:
            desc = f"**{title}**"
            if author:
                desc += f"\nby {author}"
            embed.description = desc
        if thumbnail:
            embed.set_thumbnail(url=thumbnail)
    else:
        embed.set_author(name="⏸️ Paused", icon_url=_bot_avatar(interaction))
        if title:
            desc = f"**{title}**"
            if author:
                desc += f"\nby {author}"
            embed.description = desc
        if thumbnail:
            embed.set_thumbnail(url=thumbnail)
    embed.set_footer(text=_guild_name(interaction))
    return embed


def resume_embed(interaction: nextcord.Interaction, *, title: str | None = None, author: str | None = None, thumbnail: str | None = None, was_paused: bool = True, nothing_playing: bool = False) -> nextcord.Embed:
    embed = nextcord.Embed(color=PLAY_COLOR)
    if nothing_playing:
        embed.set_author(name="▶️ Resume", icon_url=_bot_avatar(interaction))
        embed.description = "Nada esta tocando."
    elif not was_paused:
        embed.set_author(name="▶️ Already Playing", icon_url=_bot_avatar(interaction))
        if title:
            desc = f"**{title}**"
            if author:
                desc += f"\nby {author}"
            embed.description = desc
        if thumbnail:
            embed.set_thumbnail(url=thumbnail)
    else:
        embed.set_author(name="▶️ Resumed", icon_url=_bot_avatar(interaction))
        if title:
            desc = f"**{title}**"
            if author:
                desc += f"\nby {author}"
            embed.description = desc
        if thumbnail:
            embed.set_thumbnail(url=thumbnail)
    embed.set_footer(text=_guild_name(interaction))
    return embed


def leave_embed(interaction: nextcord.Interaction, *, queue_cleared: int = 0, current_title: str | None = None) -> nextcord.Embed:
    embed = nextcord.Embed(color=CONTROL_COLOR)
    embed.set_author(name="👋 Left Channel", icon_url=_bot_avatar(interaction))
    desc = "Saindo do canal de voz."
    if current_title:
        desc += f"\n**{current_title}** interrompida."
    if queue_cleared > 0:
        desc += f"\n**{queue_cleared}** faixa(s) na fila perdida(s)."
    embed.description = desc
    embed.set_footer(text=_guild_name(interaction))
    return embed


def removed_embed(
    interaction: nextcord.Interaction,
    *,
    position: int,
    remaining: int,
    title: str | None = None,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=PLAY_COLOR)
    embed.set_author(name="✅ Removed", icon_url=_bot_avatar(interaction))
    if title:
        embed.description = f"**{title}** (posicao **#{position}**) removida.\n**{remaining}** restante(s) na fila."
    else:
        embed.description = f"Track **#{position}** removida.\n**{remaining}** restante(s) na fila."
    embed.set_footer(text=_guild_name(interaction))
    return embed


def stopqueue_embed(
    interaction: nextcord.Interaction,
    *,
    cleared: int,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=PLAY_COLOR)
    embed.set_author(name="🧹 Fila Limpa", icon_url=_bot_avatar(interaction))
    if cleared > 0:
        embed.description = f"**{cleared}** faixa(s) removida(s) da fila. A musica atual continua tocando."
    else:
        embed.description = "A fila ja estava vazia."
    embed.set_footer(text=_guild_name(interaction))
    return embed


def playlist_pending_embed(
    interaction: nextcord.Interaction,
    *,
    warning: str,
    title: str | None = None,
    author: str | None = None,
    thumbnail: str | None = None,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=PAUSE_COLOR)
    embed.set_author(name="⚠️ Playlist pendente", icon_url=_bot_avatar(interaction))
    embed.description = warning
    if title:
        embed.add_field(name="Tocando agora", value=f"**{title}**" + (f"\n{author}" if author else ""), inline=False)
    if thumbnail:
        embed.set_thumbnail(url=thumbnail)
    embed.set_footer(text=f"{_guild_name(interaction)} — Tente novamente ou use uma URL alternativa")
    return embed


def error_embed(
    interaction: nextcord.Interaction,
    *,
    message: str,
) -> nextcord.Embed:
    embed = nextcord.Embed(color=ERROR_COLOR)
    embed.set_author(name="❌ Error", icon_url=_bot_avatar(interaction))
    embed.description = message
    embed.set_footer(text=_guild_name(interaction))
    return embed


def reconnect_embed(interaction: nextcord.Interaction, *, reconnected: bool, title: str | None = None, reason: str | None = None) -> nextcord.Embed:
    embed = nextcord.Embed(color=PLAY_COLOR if reconnected else ERROR_COLOR)
    if reconnected:
        embed.set_author(name="🔄 Reconectado", icon_url=_bot_avatar(interaction))
        desc = "Reconectado ao canal de voz."
        if title:
            desc += f"\nRetomando: **{title}**"
        embed.description = desc
    else:
        embed.set_author(name="🔄 Reconnect", icon_url=_bot_avatar(interaction))
        desc = "Nao foi possivel reconectar."
        if reason:
            desc += f"\nMotivo: {reason}"
        embed.description = desc
    embed.set_footer(text=_guild_name(interaction))
    return embed


def stop_embed(interaction: nextcord.Interaction, *, stopped_title: str | None = None, queue_cleared: int = 0) -> nextcord.Embed:
    embed = nextcord.Embed(color=CONTROL_COLOR)
    embed.set_author(name="⏹️ Parado", icon_url=_bot_avatar(interaction))
    desc = "Reproducao parada."
    if stopped_title:
        desc += f"\n**{stopped_title}** interrompida."
    if queue_cleared > 0:
        desc += f"\n**{queue_cleared}** faixa(s) removida(s) da fila."
    embed.description = desc
    embed.set_footer(text=_guild_name(interaction))
    return embed


def loop_embed(interaction: nextcord.Interaction, *, mode: str, track_title: str | None = None) -> nextcord.Embed:
    mode_labels = {"off": "Desativado", "track": "🔁 Faixa", "queue": "🔁 Fila"}
    label = mode_labels.get(mode, mode)
    color = PLAY_COLOR if mode != "off" else IDLE_COLOR
    embed = nextcord.Embed(color=color)
    embed.set_author(name=f"🔁 Loop: {label}", icon_url=_bot_avatar(interaction))
    if mode == "off":
        embed.description = "Loop desativado."
    elif mode == "track" and track_title:
        embed.description = f"Repetindo: **{track_title}**"
    elif mode == "queue":
        embed.description = "Repetindo a fila inteira."
    else:
        embed.description = f"Loop: **{mode}**"
    embed.set_footer(text=_guild_name(interaction))
    return embed
