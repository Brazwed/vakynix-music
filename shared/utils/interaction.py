from __future__ import annotations

import nextcord


async def defer(
    interaction: nextcord.Interaction, *, ephemeral: bool = False
) -> None:
    """Reconhece a interacao (defer) se ainda nao foi reconhecida.

    Seguro contra double-defer — checa response.is_done() antes.
    """
    response = getattr(interaction, "response", None)
    if response is not None and not response.is_done():
        await response.defer(ephemeral=ephemeral)


async def send_text(
    interaction: nextcord.Interaction,
    text: str,
    *,
    ephemeral: bool = True,
) -> None:
    """Envia texto para o usuario, via followup ou resposta direta."""
    response = getattr(interaction, "response", None)
    if response is not None and response.is_done():
        followup = getattr(interaction, "followup", None)
        if followup is not None:
            await followup.send(text, ephemeral=ephemeral)
            return
    if response is not None and hasattr(response, "send_message"):
        await response.send_message(text, ephemeral=ephemeral)
        return
    if hasattr(interaction, "send"):
        await interaction.send(text)
        return
    raise RuntimeError("interaction sem response.send_message")


async def send_music_embed(
    interaction: nextcord.Interaction,
    embed: nextcord.Embed,
    *,
    ephemeral: bool = True,
) -> None:
    """Envia embed para o usuario, via followup ou resposta direta."""
    response = getattr(interaction, "response", None)
    if response is not None and response.is_done():
        followup = getattr(interaction, "followup", None)
        if followup is not None:
            await followup.send(embed=embed, ephemeral=ephemeral)
            return
    if response is not None and hasattr(response, "send_message"):
        await response.send_message(embed=embed, ephemeral=ephemeral)
        return
    raise RuntimeError("interaction sem response.send_message")


async def send_embed(
    interaction: nextcord.Interaction,
    description: str,
    color: nextcord.Color = nextcord.Color.green(),
    title: str | None = None,
    *,
    ephemeral: bool = True,
) -> None:
    """Cria e envia um embed simples para o usuario."""
    embed = nextcord.Embed(description=description, color=color)
    if title:
        embed.title = title
    await send_music_embed(interaction, embed, ephemeral=ephemeral)
