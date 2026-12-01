"""Shared event-view helpers: redraw the event message and one character option."""

import asyncio
import io
import logging
import time
from collections import defaultdict

import discord

from . import config, i18n
from .embeds import ROLE_LABEL, build_event_embed, seat_label
from .logic import ROLES
from .utils import seatchart

log = logging.getLogger(__name__)

# The event post draws this many waiting members before the rest become a
# count: more than the admin panel, since players look for their own place.
POST_WAITLIST = 20

# Profile pictures already downloaded, by Discord's own key for the image (it
# changes when a member changes their picture). Small images, bounded count.
_AVATARS: dict[str, bytes] = {}
AVATAR_CACHE_SIZE = 600
# How long a post waits for pictures it has not seen yet. Whatever is missing
# when it runs out is drawn as initials this once and is cached for next time.
AVATAR_BUDGET_S = 1.5


async def fetch_avatars(client, guild_id: int, user_ids: list) -> dict:
    """Profile pictures (image bytes) of the members among `user_ids`.

    Best effort: a member who left, a failed download or a slow one is simply
    absent from the result, and their seat shows initials instead.
    """
    guild = client.get_guild(guild_id) if client is not None else None
    if guild is None:
        return {}
    found: dict[int, bytes] = {}

    async def one(user_id: int) -> None:
        member = guild.get_member(user_id)
        if member is None:
            return
        asset = member.display_avatar.replace(size=128, format="png")
        if asset.key not in _AVATARS:
            data = await asset.read()
            while len(_AVATARS) >= AVATAR_CACHE_SIZE:
                _AVATARS.pop(next(iter(_AVATARS)))
            _AVATARS[asset.key] = data
        found[user_id] = _AVATARS[asset.key]

    tasks = [asyncio.ensure_future(one(user_id)) for user_id in user_ids]
    if not tasks:
        return found
    _done, pending = await asyncio.wait(tasks, timeout=AVATAR_BUDGET_S)
    for task in pending:
        task.cancel()
    # Read every result so a failed download is not reported as unretrieved.
    await asyncio.gather(*tasks, return_exceptions=True)
    return found


# One lock per event message. Joining, leaving, switching roles, answering the
# check-in and the timed seat hand-over each read the party, change the
# database and compare the result across several awaits; taking this lock
# around that keeps concurrent clicks from double-promoting anyone.
EVENT_LOCKS: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


def seat_details(signups: list, classes: dict | None = None) -> tuple[dict, dict]:
    """What the seat chart prints beside each member: `(classes, characters)`.

    The class is that of the character they are bringing, else of their main
    (`classes`, from `get_main_classes`); the character is the one picked for
    this event, when there is one. Rows without those columns are fine.
    """
    classes = classes or {}
    badges, characters = {}, {}
    for s in signups:
        details = {}
        for key in ("char_class", "char_name"):
            try:
                details[key] = s[key]
            except (KeyError, IndexError):
                details[key] = None
        badges[s["user_id"]] = details["char_class"] or classes.get(s["user_id"])
        characters[s["user_id"]] = details["char_name"]
    return badges, characters


def _draw_event(
    event, signups: list, classes: dict, lang: str, avatars: dict | None = None
) -> bytes:
    """The party and waitlist of an event as a seat chart (PNG bytes)."""
    labels = {role: seat_label(role, event["compo"]) for role in ROLES}
    labels.update(
        party=i18n.t("event.party", lang),
        waiting=i18n.t("event.waitlist", lang),
        open=i18n.t("event.open_slot", lang),
        seated=i18n.t("signup.chart_seated", lang),
        more=i18n.t("signup.chart_more", lang),
    )
    badges, characters = seat_details(signups, classes)
    return seatchart.render(
        None,
        event["compo"],
        event["size"],
        signups,
        None,
        labels,
        classes=badges,
        characters=characters,
        avatars=avatars,
        max_waitlist=POST_WAITLIST,
    )


def _wants_picture(event, signups: list) -> bool:
    """Whether this event's post shows its party as a picture.

    Only a live event that fits the chart: a cancelled or completed post goes
    back to text, and a siege split into groups has no chart layout.
    """
    try:
        groups = event["groups"] or 1
    except (KeyError, IndexError):
        groups = 1
    return (
        config.EVENT_PICTURES
        and event["status"] == "open"
        and groups <= 1
        and seatchart.can_draw(event["compo"], event["size"], signups)
    )


async def event_post(
    event,
    signups: list,
    classes: dict | None,
    lang: str,
    *,
    first: bool = False,
    client=None,
) -> tuple[dict, dict | None]:
    """The event post as message kwargs: `(preferred, text_fallback)`.

    `preferred` shows the party as a picture when it can; `text_fallback` is
    then the same post with the text lists, for when Discord refuses the
    picture (None when `preferred` is already the text post).

    `first` is for the message that creates the post (`send`, which takes
    `file`). Every later redraw is an edit and always passes `attachments`:
    an edit that left it out would strand the previous picture on the post.
    With `client`, seats show the members' profile pictures.
    """
    classes = classes or {}
    text = {"embed": build_event_embed(event, signups, classes, lang)}
    if not first:
        text["attachments"] = []

    picture = None
    if _wants_picture(event, signups):
        try:
            avatars = await fetch_avatars(
                client, event["guild_id"], [s["user_id"] for s in signups]
            )
            # Drawing is CPU work: keep it off the event loop.
            picture = await asyncio.to_thread(
                _draw_event, event, signups, classes, lang, avatars
            )
        except Exception:
            log.warning("Seat chart unavailable, posting the text lists", exc_info=True)
    if picture is None:
        return text, None

    try:
        key = event["message_id"]
    except (KeyError, IndexError):
        key = "new"  # the post is being created and has no id yet
    name = f"party-{key}-{time.time_ns()}.png"
    embed = build_event_embed(event, signups, classes, lang, lists=False)
    embed.set_image(url=f"attachment://{name}")
    file = discord.File(io.BytesIO(picture), filename=name)
    preferred = {"embed": embed}
    if first:
        preferred["file"] = file
    else:
        preferred["attachments"] = [file]
    return preferred, text


async def deliver_event_post(
    action,
    event,
    signups: list,
    classes: dict | None,
    lang: str,
    *,
    first: bool = False,
    client=None,
    **extra,
):
    """Sends or edits the event post through `action`, picture first.

    `action` is the send or edit coroutine function (`channel.send`,
    `message.edit`, `interaction.response.edit_message`); `extra` goes to it
    unchanged. If Discord refuses the picture (no permission to attach files
    in that channel, an upload error), the same call is made again with the
    text lists: a sign-up must never fail because of the picture.
    """
    preferred, text = await event_post(
        event, signups, classes, lang, first=first, client=client
    )
    try:
        return await action(**preferred, **extra)
    except discord.HTTPException:
        if text is None:
            raise
        log.warning("Discord refused the seat chart, posting the text lists")
        return await action(**text, **extra)


async def refresh_event_message(client, event) -> list:
    """Redraws an event's message from the database; returns its sign-ups.

    Edits the message by id rather than through the interaction, so the party
    list also updates when the click came from an ephemeral character picker
    rather than from the event message itself. Passing no `view` leaves the
    buttons exactly as they are.
    """
    signups = await client.db.get_signups(event["message_id"])
    classes = await client.db.get_main_classes(
        event["guild_id"], [s["user_id"] for s in signups]
    )
    guild = client.get_guild(event["guild_id"])
    lang = await i18n.resolve_lang(client.db, guild)
    channel = client.get_channel(event["channel_id"])
    if channel is None:
        channel = await client.fetch_channel(event["channel_id"])
    message = channel.get_partial_message(event["message_id"])
    await deliver_event_post(message.edit, event, signups, classes, lang, client=client)
    return signups


def character_option(row, *, default: bool = False) -> discord.SelectOption:
    """One character as a dropdown entry."""
    return discord.SelectOption(
        label=row["char_name"][:100],
        value=str(row["id"]),
        description=f"{row['char_class']} · {ROLE_LABEL[row['role']]}"[:100],
        emoji=config.CLASS_EMOJI.get(row["char_class"]),
        default=default,
    )
