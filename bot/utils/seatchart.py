"""Draws the Manage queue panel as a picture: the seat chart.

One column per role with a pill for every seat, then the waitlist in calling
order. Pure drawing, no Discord dependency. Pillow is imported inside the
functions, so the bot starts without it and callers fall back to the text
card (see `views._queue_panel`).

Names are typed by members and Pillow has no font fallback, so every string
goes through `_clean`: fancy Unicode letters are folded to plain ones and
anything the font cannot draw is dropped rather than shown as an empty box.
"""

import functools
import io
import math
import unicodedata
from pathlib import Path

from ..logic import ROLES, assign, role_slots

ICONS = Path(__file__).resolve().parent.parent.parent / "assets" / "emoji"

# Drawn at twice this size and scaled down, which smooths every edge.
WIDTH = 900
SCALE = 2
PAD = 32
GAP = 12
PILL_H = 68
# Type sizes. Discord shows the picture at well under half its width (about
# 400 px in an embed, less on a phone), so these are large on purpose: a name
# drawn at 30 reads at roughly 13 px there.
T_TITLE, T_HEAD, T_NAME, T_NOTE, T_OPEN, T_INITIALS = 42, 32, 30, 26, 26, 24
# A seat that also names the character: Discord name above, character below.
T_NAME_SMALL, T_CHARACTER = 26, 21
# The waitlist and a party without role seats use two wide columns, which
# leaves room for the position, the name and the role icon.
WIDE_COLUMNS = 2
# Beyond these the picture stops being readable; callers use the text card.
MAX_PARTY = 30
MAX_WAITLIST = 12

BACKGROUND = "#FBEAF0"
INK = "#4B1528"
INK_SOFT = "#993556"
ROSE = "#D4537E"
ROSE_SOFT = "#ED93B1"
WHITE = "#FFFFFF"
# (circle, initials) pairs for the stand-in avatars.
AVATARS = (
    ("#F4C0D1", "#72243E"),
    ("#9FE1CB", "#085041"),
    ("#CECBF6", "#3C3489"),
    ("#FAC775", "#633806"),
    ("#B5D4F4", "#0C447C"),
    ("#F5C4B3", "#712B13"),
    ("#C0DD97", "#27500A"),
)


def can_draw(compo: str, size: int, signups: list) -> bool:
    """Whether this queue fits the picture (a packed siege does not).

    What counts is how many seats get drawn: every seat when they are per
    role, only the taken ones otherwise (the open rest is a single counter).
    """
    party, _waitlist = assign(compo, size, signups)
    slots = role_slots(compo, size)
    drawn = sum(slots.values()) if slots is not None else len(party)
    return drawn <= MAX_PARTY


@functools.lru_cache(maxsize=8)
def _font(size: int):
    from PIL import ImageFont

    return ImageFont.load_default(size=size * SCALE)


@functools.lru_cache(maxsize=4096)
def _drawable(char: str) -> bool:
    """Whether the font has a real glyph for `char` (not the empty box)."""
    if char == " ":
        return True
    font = _font(26)
    missing = font.getmask("￿")
    mask = font.getmask(char)
    return not (mask.size == missing.size and bytes(mask) == bytes(missing))


# Letters with no accent-free decomposition, spelled the usual way instead.
_PLAIN = str.maketrans(
    {"ø": "o", "Ø": "O", "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE"}
    | {"đ": "d", "Đ": "D", "ł": "l", "Ł": "L"}
)


def _clean(text: str) -> str:
    """`text` reduced to what the font can draw, with tidy spacing.

    The built-in font is plain Latin: an accented letter is drawn without its
    accent ("José" as "Jose") rather than left out, and anything else it
    lacks (emoji, other scripts) is dropped.
    """
    folded = unicodedata.normalize("NFKC", text or "").translate(_PLAIN)
    kept = []
    for char in folded:
        if _drawable(char):
            kept.append(char)
            continue
        base = unicodedata.normalize("NFKD", char)
        kept.extend(c for c in base if not unicodedata.combining(c) and _drawable(c))
    return " ".join("".join(kept).split()).strip(" |-_·")


def _fit(text: str, font, max_width: float) -> str:
    """`text`, shortened with an ellipsis until it fits `max_width`."""
    if font.getlength(text) <= max_width:
        return text
    while text and font.getlength(text + "…") > max_width:
        text = text[:-1]
    return text.rstrip(" |-_·") + "…"


def _initials(name: str) -> str:
    letters = [c for c in name if c.isalnum()]
    return (
        (letters[0].upper() + (letters[1].lower() if len(letters) > 1 else ""))
        if letters
        else ""
    )


def _heart(draw, cx: float, cy: float, size: float, fill) -> None:
    points = []
    for step in range(60):
        t = step / 60 * 2 * math.pi
        x = 16 * math.sin(t) ** 3
        y = (
            13 * math.cos(t)
            - 5 * math.cos(2 * t)
            - 2 * math.cos(3 * t)
            - math.cos(4 * t)
        )
        points.append((cx + x * size / 32, cy - y * size / 32))
    draw.polygon(points, fill=fill)


@functools.lru_cache(maxsize=64)
def _icon(name: str, size: int):
    """A role or class icon from the repo's emoji pack, or None without one."""
    from PIL import Image

    path = ICONS / f"{name}.png"
    if not path.is_file():
        return None
    return Image.open(path).convert("RGBA").resize((size, size), Image.LANCZOS)


def class_icon(char_class: str | None) -> str | None:
    """The icon name for a class ("Fist Fighter" -> "fistfighter")."""
    if not char_class:
        return None
    return "".join(c for c in char_class.lower() if c.isalnum()) or None


class _Canvas:
    """A drawing surface in display pixels; everything is scaled on the way in."""

    def __init__(self, height: int):
        from PIL import Image, ImageDraw

        self.image = Image.new("RGB", (WIDTH * SCALE, height * SCALE), BACKGROUND)
        self.draw = ImageDraw.Draw(self.image)

    def text(self, xy, text, size, fill, anchor="lm", bold=False):
        self.draw.text(
            (xy[0] * SCALE, xy[1] * SCALE),
            text,
            font=_font(size),
            fill=fill,
            anchor=anchor,
            stroke_width=SCALE // 2 if bold else 0,
            stroke_fill=fill,
        )

    def width(self, text, size) -> float:
        return _font(size).getlength(text) / SCALE

    def pill(self, box, fill=None, outline=None, line=0):
        x0, y0, x1, y1 = (v * SCALE for v in box)
        self.draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=(y1 - y0) / 2,
            fill=fill,
            outline=outline,
            width=line * SCALE,
        )

    def dotted_pill(self, box, colour):
        """An empty seat: a pill traced in dots."""
        x0, y0, x1, y1 = box
        r = (y1 - y0) / 2
        straight = (x1 - r) - (x0 + r)
        arc = math.pi * r
        count = round((2 * straight + 2 * arc) / 12)
        points = []
        for index in range(count):
            # Walk the outline at an even pace: top edge, right cap, bottom
            # edge, left cap.
            d = index / count * (2 * straight + 2 * arc)
            if d < straight:
                points.append((x0 + r + d, y0))
            elif d < straight + arc:
                a = (d - straight) / r
                points.append((x1 - r + r * math.sin(a), y0 + r - r * math.cos(a)))
            elif d < 2 * straight + arc:
                points.append((x1 - r - (d - straight - arc), y1))
            else:
                a = (d - 2 * straight - arc) / r
                points.append((x0 + r - r * math.sin(a), y0 + r + r * math.cos(a)))
        for px, py in points:
            self.draw.ellipse(
                (
                    (px - 2) * SCALE,
                    (py - 2) * SCALE,
                    (px + 2) * SCALE,
                    (py + 2) * SCALE,
                ),
                fill=colour,
            )

    def circle(self, cx, cy, r, fill):
        self.draw.ellipse(
            ((cx - r) * SCALE, (cy - r) * SCALE, (cx + r) * SCALE, (cy + r) * SCALE),
            fill=fill,
        )

    def heart(self, cx, cy, size, fill):
        _heart(self.draw, cx * SCALE, cy * SCALE, size * SCALE, fill)

    def icon(self, role, cx, cy, size) -> bool:
        icon = _icon(role, size * SCALE)
        if icon is None:
            return False
        self.image.paste(
            icon, (int((cx - size / 2) * SCALE), int((cy - size / 2) * SCALE)), icon
        )
        return True

    def png(self) -> bytes:
        from PIL import Image

        final = self.image.resize((WIDTH, self.image.height // SCALE), Image.LANCZOS)
        out = io.BytesIO()
        final.save(out, format="PNG", optimize=True)
        return out.getvalue()


def _seat(
    canvas,
    box,
    signup,
    picked: bool,
    prefix: str = "",
    role_icon=None,
    badge=None,
    character: str | None = None,
):
    """One taken seat: a round badge, the name, and a ring when picked.

    The badge is the member's class icon when `badge` names one, and their
    initials on a pastel circle otherwise. `character` is the character they
    are bringing; when it is not simply their Discord name it is printed
    under it, since that is the name a raid leader invites in game.
    """
    x0, y0, x1, y1 = box
    canvas.pill(box, fill=WHITE)
    if picked:
        canvas.pill(box, outline=ROSE, line=4)
    cy = (y0 + y1) / 2
    name = _clean(signup["display_name"]) or "?"
    circle, ink = AVATARS[signup["user_id"] % len(AVATARS)]
    canvas.circle(x0 + PILL_H / 2, cy, PILL_H / 2 - 6, circle)
    initials = _initials(name)
    if badge and canvas.icon(badge, x0 + PILL_H / 2, cy, PILL_H - 26):
        pass
    elif initials:
        canvas.text(
            (x0 + PILL_H / 2, cy), initials, T_INITIALS, ink, anchor="mm", bold=True
        )
    else:
        canvas.heart(x0 + PILL_H / 2, cy + 1, 26, ink)
    right = x1 - 18
    if role_icon:
        canvas.icon(role_icon, x1 - 34, cy, 36)
        right = x1 - 60
    left = x0 + PILL_H + 2
    room = (right - left) * SCALE
    character = _clean(character or "")
    if character and character.casefold() != name.casefold():
        label = _fit(prefix + name, _font(T_NAME_SMALL), room)
        canvas.text((left, cy - 12), label, T_NAME_SMALL, INK, bold=picked)
        below = _fit(character, _font(T_CHARACTER), room)
        canvas.text((left, cy + 16), below, T_CHARACTER, INK_SOFT)
    else:
        label = _fit(prefix + name, _font(T_NAME), room)
        canvas.text((left, cy), label, T_NAME, INK, bold=picked)


def _open_seat(canvas, box, label: str):
    x0, y0, x1, y1 = box
    canvas.dotted_pill(box, ROSE_SOFT)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    width = canvas.width(label, T_OPEN)
    canvas.heart(cx - width / 2 - 16, cy + 1, 22, ROSE_SOFT)
    canvas.text((cx - width / 2 + 2, cy), label, T_OPEN, INK_SOFT)


def render(
    title: str | None,
    compo: str,
    size: int,
    signups: list,
    selected: int | None,
    labels: dict,
    *,
    classes: dict | None = None,
    characters: dict | None = None,
    max_waitlist: int = MAX_WAITLIST,
) -> bytes:
    """The seat chart as PNG bytes.

    `signups` rows need `user_id`, `role` and `display_name`. `labels` holds
    the words to print: one per role, plus "party", "waiting", "open",
    "seated" (with {n} and {size}) and "more" (with {n}).

    `title=None` leaves the title row out, for the event post, whose embed
    already carries the name. `classes` maps a user id to their class, drawn
    as the badge on their seat, and `characters` to the character they are
    bringing, printed under their name. `max_waitlist` is how many waiting
    members are drawn before the rest become a count.
    """
    classes = classes or {}
    characters = characters or {}

    def extras(s) -> dict:
        return {
            "badge": class_icon(classes.get(s["user_id"])),
            "character": characters.get(s["user_id"]),
        }

    party, waitlist = assign(compo, size, signups)
    slots = role_slots(compo, size)
    inner = WIDTH - 2 * PAD
    step = PILL_H + 10

    if slots is not None:
        party_rows = max(slots.values())
        seats = sum(slots.values())
    else:
        # Without role seats the open places are all alike: one pill counts
        # them, rather than a wall of identical empty ones.
        open_seats = max(size - len(party), 0)
        party_rows = math.ceil((len(party) + (1 if open_seats else 0)) / WIDE_COLUMNS)
        party_rows = max(party_rows, 1)
        seats = size
    shown_wait = waitlist[:max_waitlist]
    wait_rows = math.ceil(len(shown_wait) / WIDE_COLUMNS)

    header_h = 84 if title is not None else 0
    column_head = 64
    height = PAD + header_h + column_head + party_rows * step + PAD - 10
    if waitlist:
        height += 70 + wait_rows * step + (40 if len(waitlist) > max_waitlist else 0)
    canvas = _Canvas(int(height))

    # ----- Title -----
    if title is not None:
        y = PAD + 30
        canvas.heart(PAD + 18, y + 1, 34, ROSE)
        seated = labels["seated"].format(n=len(party), size=seats)
        seated_w = canvas.width(seated, T_NOTE)
        name = _fit(
            _clean(title) or "…",
            _font(T_TITLE),
            (inner - 50 - seated_w - 24) * SCALE,
        )
        canvas.text((PAD + 46, y), name, T_TITLE, INK, bold=True)
        canvas.text((WIDTH - PAD, y + 4), seated, T_NOTE, INK_SOFT, anchor="rm")
    top = PAD + header_h

    def box(col: int, row: int, base: float, columns: int = 3):
        width = (inner - (columns - 1) * GAP) / columns
        x0 = PAD + col * (width + GAP)
        y0 = base + row * step
        return (x0, y0, x0 + width, y0 + PILL_H)

    # ----- The party -----
    if slots is not None:
        col_w = (inner - 2 * GAP) / 3
        for col, role in enumerate(ROLES):
            members = [s for s in party if s["role"] == role]
            cx = PAD + col * (col_w + GAP) + col_w / 2
            head = f"{labels[role]} {len(members)}/{slots[role]}"
            head_w = canvas.width(head, T_HEAD)
            canvas.icon(role, cx - head_w / 2 - 22, top + 24, 38)
            canvas.text((cx - head_w / 2 + 4, top + 24), head, T_HEAD, INK, bold=True)
            for row in range(slots[role]):
                seat = box(col, row, top + column_head)
                if row < len(members):
                    s = members[row]
                    _seat(canvas, seat, s, s["user_id"] == selected, **extras(s))
                else:
                    _open_seat(canvas, seat, labels["open"])
    else:
        head = f"{labels['party']} {len(party)}/{size}"
        canvas.text((PAD, top + 24), head, T_HEAD, INK, bold=True)
        for index in range(party_rows * WIDE_COLUMNS):
            seat = box(
                index % WIDE_COLUMNS,
                index // WIDE_COLUMNS,
                top + column_head,
                WIDE_COLUMNS,
            )
            if index < len(party):
                s = party[index]
                _seat(
                    canvas,
                    seat,
                    s,
                    s["user_id"] == selected,
                    role_icon=s["role"],
                    **extras(s),
                )
            elif index == len(party) and open_seats:
                _open_seat(canvas, seat, f"{open_seats} {labels['open']}")

    # ----- The waitlist -----
    if waitlist:
        base = top + column_head + party_rows * step + 16
        canvas.text(
            (PAD, base + 22),
            f"{labels['waiting']} {len(waitlist)}",
            T_HEAD,
            INK,
            bold=True,
        )
        for index, s in enumerate(shown_wait):
            seat = box(
                index % WIDE_COLUMNS, index // WIDE_COLUMNS, base + 54, WIDE_COLUMNS
            )
            _seat(
                canvas,
                seat,
                s,
                s["user_id"] == selected,
                prefix=f"{index + 1} · ",
                role_icon=s["role"],
                **extras(s),
            )
        if len(waitlist) > max_waitlist:
            more = labels["more"].format(n=len(waitlist) - max_waitlist)
            canvas.text(
                (PAD, base + 54 + wait_rows * step + 14), more, T_NOTE, INK_SOFT
            )

    return canvas.png()
