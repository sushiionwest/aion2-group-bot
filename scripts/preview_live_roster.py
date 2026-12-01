#!/usr/bin/env python3
"""One-off look test for the "static art, live roster" event post.

Posts ONE message built from Discord's layout blocks: fixed art (banner,
ribbons, divider) from this repository, and under it a roster made of text and
the bot's own emoji, which is what lets it update without any picture
reloading. The roster is read (read-only) from a real event in the bot's
database, so the test shows members' real profile pictures and class icons.

It does not touch the bot or any existing post. Nobody is pinged (mentions are
switched off for the message) and the buttons are disabled.

What it creates, and leaves behind:
  * one message in the given channel (unless --cleanup deletes it again);
  * bot emoji named kk_* (blossoms, the bell, role and class icons) and kka_<user id>
    (one per member's profile picture), reused on later runs.

Usage, with DISCORD_TOKEN in the environment:
    python preview_live_roster.py --db bot.db --roster "Ludra Learning List" \\
        --channel-of "Seat chart test" [--cleanup]
"""

import argparse
import asyncio
import io
import os
import sqlite3
import time
import urllib.request

import discord
from discord import ui
from PIL import Image, ImageDraw

ART = (
    "https://raw.githubusercontent.com/sushiionwest/aion2-group-bot"
    "/feat/live-roster/assets"
)
# The rose of the banner character's bow. The art's address carries a version
# so Discord fetches a redrawn piece instead of showing its cached copy.
PINK = 0xDD6B89
ART_VERSION = "3"
# The support raid the test is laid out as: seats per role, in display order.
SEATS = (("tank", "Tank", 2), ("heal", "Support", 4), ("dps", "DPS", 4))
CLASSES = (
    "gladiator",
    "templar",
    "assassin",
    "ranger",
    "sorcerer",
    "spiritmaster",
    "cleric",
    "chanter",
)


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "kisk-preview"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read()


def round_png(data: bytes, size: int = 128) -> bytes:
    """A profile picture cut to a circle on a transparent square."""
    photo = Image.open(io.BytesIO(data))
    photo.seek(0)
    photo = photo.convert("RGBA").resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    photo.putalpha(mask)
    out = io.BytesIO()
    photo.save(out, format="PNG")
    return out.getvalue()


def read_roster(db_path: str, title: str) -> tuple[int, list[dict]]:
    """(guild id, sign-ups in queue order) of the newest event titled like `title`."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    event = conn.execute(
        "SELECT * FROM events WHERE title LIKE ? ORDER BY message_id DESC LIMIT 1",
        (title,),
    ).fetchone()
    if event is None:
        raise SystemExit(f"No event titled like {title!r}")
    rows = conn.execute(
        """SELECT s.user_id, s.role, s.display_name, p.char_name,
                  COALESCE(p.char_class,
                           (SELECT m.char_class FROM profiles m
                             WHERE m.guild_id = ? AND m.user_id = s.user_id
                               AND m.is_main = 1)) AS char_class
             FROM signups s LEFT JOIN profiles p ON p.id = s.character_id
            WHERE s.message_id = ?
            ORDER BY s.priority DESC, s.joined_at""",
        (event["guild_id"], event["message_id"]),
    ).fetchall()
    return event["guild_id"], [dict(row) for row in rows]


def channel_of(db_path: str, title: str) -> int:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    row = conn.execute(
        "SELECT channel_id FROM events WHERE title LIKE ? "
        "ORDER BY message_id DESC LIMIT 1",
        (title,),
    ).fetchone()
    if row is None:
        raise SystemExit(f"No event titled like {title!r}")
    return row[0]


def split(signups: list[dict]) -> tuple[dict, list[dict]]:
    """Seats per role in sign-up order; whoever does not fit waits."""
    seated = {role: [] for role, _label, _n in SEATS}
    limit = {role: n for role, _label, n in SEATS}
    waiting = []
    for s in signups:
        if len(seated[s["role"]]) < limit[s["role"]]:
            seated[s["role"]].append(s)
        else:
            waiting.append(s)
    return seated, waiting


def member_line(s: dict, emoji: dict, prefix: str = "", role_icon: bool = False) -> str:
    """One member: picture, name, class emblem, and the character they bring."""
    picture = emoji.get(f"kka_{s['user_id']}", "👤")
    parts = [f"{prefix}{picture} <@{s['user_id']}>"]
    emblem = emoji.get(
        "kk_" + "".join(c for c in (s["char_class"] or "").lower() if c.isalnum())
    )
    if emblem:
        parts.append(str(emblem))
    if role_icon:
        parts.append(str(emoji.get(f"kk_{s['role']}", "")))
    character = s["char_name"]
    if character and character.casefold() != s["display_name"].casefold():
        parts.append(f"· {character}")
    return " ".join(part for part in parts if part)


def class_member_line(
    s: dict, emoji: dict, prefix: str = "", role_label: str = ""
) -> str:
    """One member with one icon: class emblem, name, and optional alt/role."""
    emblem = emoji.get(
        "kk_" + "".join(c for c in (s["char_class"] or "").lower() if c.isalnum())
    )
    if emblem:
        head = f"{prefix}{emblem} <@{s['user_id']}>"
    elif prefix:
        head = f"{prefix}<@{s['user_id']}>"
    else:
        head = f"• <@{s['user_id']}>"
    parts = [head]
    character = s["char_name"]
    if character and character.casefold() != s["display_name"].casefold():
        parts.append(f"· {character}")
    if role_label:
        parts.append(f"· {role_label}")
    return " ".join(parts)


def other_signups(db_path: str, roster_title: str, limit: int = 4) -> list[tuple]:
    """(title, link) of the other open events, newest first.

    Printed on the post so that someone looking at one sign-up learns the
    others exist, even when they have scrolled out of sight.
    """
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rows = conn.execute(
        """SELECT title, guild_id, channel_id, message_id FROM events
            WHERE status = 'open' AND title NOT LIKE ? AND title NOT LIKE '%test%'
            ORDER BY message_id DESC LIMIT ?""",
        (roster_title, limit),
    ).fetchall()
    return [
        (title, f"https://discord.com/channels/{guild}/{channel}/{message}")
        for title, guild, channel, message in rows
    ]


def chip(s: dict, emoji: dict, prefix: str = "") -> str:
    """One member as a short inline piece: picture, class emblem, name."""
    picture = emoji.get(f"kka_{s['user_id']}", "👤")
    emblem = emoji.get(
        "kk_" + "".join(c for c in (s["char_class"] or "").lower() if c.isalnum()), ""
    )
    text = f"{prefix}{picture}{emblem} <@{s['user_id']}>"
    character = s["char_name"]
    if character and character.casefold() != s["display_name"].casefold():
        text += f" ({character})"
    return text


def build_compact(
    signups: list[dict], emoji: dict, starts_at: int, also_open: list[tuple]
) -> ui.LayoutView:
    """The short version: no banner or ribbons, and members share lines.

    The character sits beside the title as a small portrait, each role is one
    paragraph, and the post ends by saying how to sign up and what else is
    open.
    """
    seated, waiting = split(signups)
    full, empty = str(emoji["kk_sakura"]), str(emoji["kk_sakura_open"])
    gap = "\u2003"  # an em space keeps members apart where plain spaces collapse
    needs = [
        f"{seats - len(seated[role])} {label}"
        for role, label, seats in SEATS
        if seats > len(seated[role])
    ]
    head = (
        "## 🧪 Compact test · Ludra Monday [Normal]\n"
        f"**Raid** • 🕘 <t:{starts_at}:F> (<t:{starts_at}:R>)\n"
    )
    head += (
        f"🌸 **Still looking for:** {', '.join(needs)}"
        if needs
        else "🌸 **Full!** New sign-ups join the waitlist."
    )
    view = ui.LayoutView(timeout=None)
    box = ui.Container(accent_colour=PINK)
    box.add_item(
        ui.Section(
            ui.TextDisplay(head),
            accessory=ui.Thumbnail(f"{ART}/roster/mascot.jpg?v={ART_VERSION}"),
        )
    )
    lines = []
    for role, label, seats in SEATS:
        members = seated[role]
        hearts = full * len(members) + empty * (seats - len(members))
        lines.append(f"{emoji.get(f'kk_{role}', '')} **{label}** {hearts}")
        if members:
            lines.append(gap.join(chip(s, emoji) for s in members))
    if waiting:
        lines.append(f"{emoji.get('kk_bell', '⏳')} **Waitlist** · {len(waiting)}")
        lines.append(
            gap.join(chip(s, emoji, f"{n}. ") for n, s in enumerate(waiting, start=1))
        )
    box.add_item(ui.TextDisplay("\n".join(lines)))
    box.add_item(ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
    foot = "👇 **Tap Tank, Support or DPS to sign up.** Changed your mind? Tap Leave."
    if also_open:
        links = " · ".join(f"[{title}]({link})" for title, link in also_open)
        foot += f"\n-# 📌 Other sign-ups open right now: {links}"
    foot += "\n-# Look test only: nobody was pinged and the buttons are switched off."
    box.add_item(ui.TextDisplay(foot))
    box.add_item(_buttons(emoji))
    view.add_item(box)
    return view


def build_balanced(
    signups: list[dict], emoji: dict, starts_at: int, also_open: list[tuple]
) -> ui.LayoutView:
    """Between the two, and built so nobody has to work out what to do.

    The action comes first: straight under the title, one line says to tap a
    role and the buttons themselves say what is open ("Support · 3 open").
    A role that is full turns grey and offers the waitlist, so the coloured
    button is always the one that gets you a seat. The roster follows as
    plain reference: a heading with its count and one line per member with
    only their class emblem (no profile picture), no ribbons, and no seat
    meters. One small line links the other sign-ups.
    """
    seated, waiting = split(signups)
    role_labels = {role: label for role, label, _seats in SEATS}
    view = ui.LayoutView(timeout=None)
    box = ui.Container(accent_colour=PINK)
    box.add_item(
        ui.MediaGallery(
            discord.MediaGalleryItem(f"{ART}/roster/banner-slim.jpg?v={ART_VERSION}")
        )
    )
    box.add_item(
        ui.TextDisplay(
            "## Ludra Monday [Normal]\n"
            f"🕘 <t:{starts_at}:F> · starts <t:{starts_at}:R>\n"
            "**Tap your role to join** 👇"
        )
    )
    styles = {
        "tank": discord.ButtonStyle.primary,
        "heal": discord.ButtonStyle.success,
        "dps": discord.ButtonStyle.danger,
    }
    row = ui.ActionRow()
    for role, label, seats in SEATS:
        free = seats - len(seated[role])
        row.add_item(
            ui.Button(
                label=f"{label} · {free} open" if free else f"{label} · waitlist",
                emoji=emoji.get(f"kk_{role}"),
                style=styles[role] if free else discord.ButtonStyle.secondary,
                custom_id=f"preview:{role}",
            )
        )
    row.add_item(
        ui.Button(
            label="Leave",
            style=discord.ButtonStyle.secondary,
            custom_id="preview:leave",
        )
    )
    box.add_item(row)
    for role, label, seats in SEATS:
        members = seated[role]
        box.add_item(ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
        lines = [f"{emoji.get(f'kk_{role}', '')} **{label}** · {len(members)}/{seats}"]
        lines += [class_member_line(s, emoji) for s in members]
        box.add_item(ui.TextDisplay("\n".join(lines)))
    if waiting:
        box.add_item(ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
        lines = [f"**Waitlist** · {len(waiting)}"]
        lines += [
            class_member_line(
                s,
                emoji,
                prefix=f"{n}. ",
                role_label=role_labels.get(s["role"], ""),
            )
            for n, s in enumerate(waiting, start=1)
        ]
        box.add_item(ui.TextDisplay("\n".join(lines)))
    foot = []
    if also_open:
        links = " · ".join(f"[{title}]({link})" for title, link in also_open)
        foot.append(f"-# More sign-ups: {links}")
    foot.append("-# Test post: nobody was pinged, and the buttons do nothing yet.")
    box.add_item(ui.TextDisplay("\n".join(foot)))
    view.add_item(box)
    return view


def _buttons(emoji: dict) -> ui.ActionRow:
    row = ui.ActionRow()
    for role, label, style in (
        ("tank", "Tank", discord.ButtonStyle.primary),
        ("heal", "Support", discord.ButtonStyle.success),
        ("dps", "DPS", discord.ButtonStyle.danger),
    ):
        row.add_item(
            ui.Button(
                label=label,
                emoji=emoji.get(f"kk_{role}"),
                style=style,
                disabled=True,
                custom_id=f"preview:{role}",
            )
        )
    row.add_item(
        ui.Button(
            label="Leave",
            emoji="🚪",
            style=discord.ButtonStyle.secondary,
            disabled=True,
            custom_id="preview:leave",
        )
    )
    return row


def build(signups: list[dict], emoji: dict, starts_at: int) -> ui.LayoutView:
    seated, waiting = split(signups)
    full, empty = str(emoji["kk_sakura"]), str(emoji["kk_sakura_open"])
    view = ui.LayoutView(timeout=None)
    box = ui.Container(accent_colour=PINK)
    box.add_item(
        ui.MediaGallery(
            discord.MediaGalleryItem(f"{ART}/roster/banner.jpg?v={ART_VERSION}")
        )
    )
    box.add_item(
        ui.TextDisplay(
            "## 🧪 Layout test · Ludra Monday [Normal]\n"
            f"**Raid** • 🕘 <t:{starts_at}:F> (<t:{starts_at}:R>)\n"
            "-# A look test with a real roster. Not a real event: nobody was "
            "pinged and the buttons are switched off."
        )
    )
    for role, _label, seats in SEATS:
        members = seated[role]
        ribbon = "support" if role == "heal" else role
        box.add_item(
            ui.MediaGallery(
                discord.MediaGalleryItem(
                    f"{ART}/roster/ribbon-{ribbon}.png?v={ART_VERSION}"
                )
            )
        )
        hearts = full * len(members) + empty * (seats - len(members))
        lines = [f"{hearts}  **{len(members)} of {seats}**"]
        lines += [member_line(s, emoji) for s in members]
        box.add_item(ui.TextDisplay("\n".join(lines)))
    if waiting:
        box.add_item(
            ui.MediaGallery(
                discord.MediaGalleryItem(f"{ART}/roster/divider.png?v={ART_VERSION}")
            )
        )
        lines = [f"{emoji.get('kk_bell', '⏳')} **Waitlist** · {len(waiting)}"]
        lines += [
            member_line(s, emoji, prefix=f"{n}. ", role_icon=True)
            for n, s in enumerate(waiting, start=1)
        ]
        box.add_item(ui.TextDisplay("\n".join(lines)))
    row = ui.ActionRow()
    for role, label, style in (
        ("tank", "Tank", discord.ButtonStyle.primary),
        ("heal", "Support", discord.ButtonStyle.success),
        ("dps", "DPS", discord.ButtonStyle.danger),
    ):
        row.add_item(
            ui.Button(
                label=label,
                emoji=emoji.get(f"kk_{role}"),
                style=style,
                disabled=True,
                custom_id=f"preview:{role}",
            )
        )
    row.add_item(
        ui.Button(
            label="Leave",
            emoji="🚪",
            style=discord.ButtonStyle.secondary,
            disabled=True,
            custom_id="preview:leave",
        )
    )
    box.add_item(row)
    view.add_item(box)
    return view


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument(
        "--roster", required=True, help="title of the event to copy the roster from"
    )
    parser.add_argument(
        "--channel-of",
        required=True,
        help="title of an event whose channel gets the test",
    )
    parser.add_argument(
        "--cleanup", action="store_true", help="delete the test message again"
    )
    parser.add_argument(
        "--replace",
        type=int,
        nargs="*",
        default=[],
        help="ids of earlier test messages to delete first",
    )
    parser.add_argument(
        "--balanced", action="store_true", help="post the in-between version"
    )
    parser.add_argument("--compact", action="store_true", help="post the short version")
    parser.add_argument(
        "--refresh-classes",
        action="store_true",
        help="re-upload the class emblems (after their art changed)",
    )
    args = parser.parse_args()

    guild_id, signups = read_roster(args.db, args.roster)
    channel_id = channel_of(args.db, args.channel_of)
    print(f"roster: {len(signups)} sign-up(s)")

    client = discord.Client(intents=discord.Intents.none())
    await client.login(os.environ["DISCORD_TOKEN"])
    try:
        emoji = {e.name: e for e in await client.fetch_application_emojis()}
        created = 0

        async def ensure(name: str, load) -> None:
            nonlocal created
            if name in emoji:
                return
            emoji[name] = await client.create_application_emoji(name=name, image=load())
            created += 1

        if not args.balanced:
            for name, file in (
                ("kk_sakura", "sakura-full"),
                ("kk_sakura_open", "sakura-open"),
                ("kk_bell", "bell"),
            ):
                await ensure(name, lambda file=file: fetch(f"{ART}/roster/{file}.png"))
        for role in ("tank", "heal", "dps"):
            await ensure(
                f"kk_{role}", lambda role=role: fetch(f"{ART}/emoji/{role}.png")
            )
        if args.refresh_classes:
            for name in CLASSES:
                old = emoji.pop(f"kk_{name}", None)
                if old is not None:
                    await old.delete()
        wanted = {
            "".join(c for c in (s["char_class"] or "").lower() if c.isalnum())
            for s in signups
        }
        for name in CLASSES:
            if name in wanted:
                await ensure(
                    f"kk_{name}", lambda name=name: fetch(f"{ART}/emoji/{name}.png")
                )

        if not args.balanced:
            guild = await client.fetch_guild(guild_id, with_counts=False)
            for s in signups:
                name = f"kka_{s['user_id']}"
                if name in emoji:
                    continue
                try:
                    member = await guild.fetch_member(s["user_id"])
                    data = await member.display_avatar.replace(
                        size=128, format="png"
                    ).read()
                    emoji[name] = await client.create_application_emoji(
                        name=name, image=round_png(data)
                    )
                    created += 1
                except discord.HTTPException as error:
                    print(f"no picture for {s['user_id']}: {error.status}")

        starts_at = int(time.time()) + 2 * 3600
        if args.balanced:
            view = build_balanced(
                signups, emoji, starts_at, other_signups(args.db, args.roster)
            )
        elif args.compact:
            view = build_compact(
                signups, emoji, starts_at, other_signups(args.db, args.roster)
            )
        else:
            view = build(signups, emoji, starts_at)
        print(f"blocks: {view.total_children_count} of 40")
        channel = client.get_partial_messageable(channel_id)
        for old_id in args.replace:
            try:
                await channel.get_partial_message(old_id).delete()
                print("earlier test message deleted")
            except discord.HTTPException as error:
                print(f"earlier test message not deleted: {error.status}")
        message = await channel.send(
            view=view, allowed_mentions=discord.AllowedMentions.none()
        )
        print(f"posted message {message.id}; members pinged: {len(message.mentions)}")
        print(f"emoji created this run: {created}; bot emoji in total: {len(emoji)}")
        if args.cleanup:
            await message.delete()
            print("test message deleted again")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
