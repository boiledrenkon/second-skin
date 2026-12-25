FORMATS = ("list", "full-list", "map", "full-map")
SIMPLE = ("content", "name", "created_at", "edited_at", "reactions", "message_id")
FULL = (
    "activity",
    "application",
    "attachments",
    "channel",
    "channel_mentions",
    "clean_content",
    "embeds",
    "guild",
    "jump_url",
    "mention_everyone",
    "mentions",
    "nonce",
    "pinned",
    "raw_channel_mentions",
    "raw_mentions",
    "raw_role_mentions",
    "reference",
    "role_mentions",
    "stickers",
    "system_content",
    "tts",
    "type",
    "webhook_id",
)


def carve(whisp, full):
    """A message's fields: SIMPLE, plus FULL if asked for."""
    tablet = {
        "content": whisp.content,
        "name": whisp.author.name,
        "created_at": whisp.created_at,
        "edited_at": whisp.edited_at,
        "reactions": whisp.reactions,
        "message_id": whisp.id,
    }
    if full:
        tablet.update({field: getattr(whisp, field) for field in FULL})
    return tablet


def form(spec, tablets):
    """Arrange carved messages in one of FORMATS."""
    if not spec.startswith("full"):
        tablets = [{field: tablet[field] for field in SIMPLE} for tablet in tablets]
    if spec.endswith("list"):
        return tablets
    return {
        "{created_at}###{name}###{message_id}".format(**tablet): tablet
        for tablet in tablets
    }
