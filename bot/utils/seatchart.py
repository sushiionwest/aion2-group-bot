"""Draws an event's party as a picture: the seat chart.

One panel per role with a pill for every seat, then the waitlist in calling
order. Used on the event post and in the Manage queue panel. Pure drawing, no
Discord dependency. Pillow is imported inside the functions, so the bot
starts without it and callers fall back to the text lists.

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

ASSETS = Path(__file__).resolve().parent.parent.parent / "assets"
ICONS = ASSETS / "emoji"
# Fredoka (SIL Open Font License, see assets/fonts/OFL.txt): rounded and
# friendly, and it covers accented Latin. Without the file the chart falls
# back to Pillow's built-in font.
FONT_FILE = ASSETS / "fonts" / "Fredoka.ttf"
REGULAR, MEDIUM, BOLD = 400, 500, 600

# Drawn at twice this size and scaled down, which smooths every edge.
WIDTH = 900
SCALE = 2
PAD = 26
GAP = 12
PANEL_PAD = 10
PILL_H = 68
# Type sizes. Discord shows the picture at well under half its width (about
# 400 px in an embed, less on a phone), so these are large on purpose: a name
# drawn at 30 reads at roughly 13 px there.
T_TITLE, T_HEAD, T_NAME, T_NOTE, T_OPEN, T_INITIALS = 42, 31, 29, 26, 26, 24
# A seat that also names the character: Discord name above, character below.
T_NAME_SMALL, T_CHARACTER = 26, 21
# The waitlist and a party without role seats use two wide columns, which
# leaves room for the position, the name and the role icon.
WIDE_COLUMNS = 2
# Beyond these the picture stops being readable; callers use the text card.
MAX_PARTY = 30
MAX_WAITLIST = 12

BG_TOP, BG_BOTTOM = (254, 240, 245), (249, 219, 231)
PANEL = (255, 255, 255, 150)
SPECKLE = (244, 192, 209, 150)
SHADOW = (201, 95, 135, 70)
INK = "#4B1528"
INK_SOFT = "#993556"
ROSE = "#D4537E"
ROSE_SOFT = "#ED93B1"
WHITE = "#FFFFFF"
# (circle, initials) pairs for members without a profile picture.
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


@functools.lru_cache(maxsize=32)
def _font(size: int, weight: int = MEDIUM):
    from PIL import ImageFont

    try:
        font = ImageFont.truetype(str(FONT_FILE), size * SCALE)
        # Slightly narrow: names are the longest text and the pills are short.
        font.set_variation_by_axes([weight, 90])
        return font
    except OSError:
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

    A letter the font lacks is tried without its accent ("José" as "Jose")
    before it is given up on; anything else it lacks (emoji, other scripts)
    is dropped.
    """
    kept = []
    for char in unicodedata.normalize("NFKC", text or ""):
        if _drawable(char):
            kept.append(char)
            continue
        base = unicodedata.normalize("NFKD", char.translate(_PLAIN))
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
    if not letters:
        return ""
    return letters[0].upper() + (letters[1].lower() if len(letters) > 1 else "")


def _heart_points(cx: float, cy: float, size: float) -> list:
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
    return points


def _spark_points(cx: float, cy: float, size: float) -> list:
    """A four-pointed sparkle."""
    r, w = size / 2, size / 9
    return [
        (cx, cy - r),
        (cx + w, cy - w),
        (cx + r, cy),
        (cx + w, cy + w),
        (cx, cy + r),
        (cx - w, cy + w),
        (cx - r, cy),
        (cx - w, cy - w),
    ]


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


def _round_photo(data: bytes, size: int):
    """A profile picture cut to a circle, or None if it cannot be read."""
    from PIL import Image, ImageDraw

    try:
        photo = Image.open(io.BytesIO(data))
        photo.seek(0)  # an animated avatar: its first frame
        photo = photo.convert("RGBA").resize((size, size), Image.LANCZOS)
    except Exception:
        return None
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    photo.putalpha(mask)
    return photo


class _Canvas:
    """Three layers in display pixels: backdrop, soft shadows, and the seats.

    Everything is scaled up on the way in. Shadows are drawn sharp on their
    own layer and blurred once at the end, which is what makes the pills look
    lifted off the page.
    """

    def __init__(self, height: int):
        from PIL import Image, ImageDraw

        size = (WIDTH * SCALE, height * SCALE)
        self.height = height
        self.backdrop = Image.new("RGBA", size)
        self.back = ImageDraw.Draw(self.backdrop)
        for y in range(size[1]):
            t = y / max(size[1] - 1, 1)
            colour = tuple(
                round(a + (b - a) * t) for a, b in zip(BG_TOP, BG_BOTTOM, strict=True)
            )
            self.back.line(((0, y), (size[0], y)), fill=(*colour, 255))
        self.shadows = Image.new("RGBA", size, (0, 0, 0, 0))
        self.shade = ImageDraw.Draw(self.shadows)
        self.image = Image.new("RGBA", size, (0, 0, 0, 0))
        self.draw = ImageDraw.Draw(self.image)

    # ----- Backdrop -----

    def speckle(self):
        """A few faint sparkles and hearts along the edges of the backdrop."""
        spots = (
            (0.035, 0.10, 26, "spark"),
            (0.965, 0.16, 22, "heart"),
            (0.50, 0.035, 16, "spark"),
            (0.975, 0.62, 24, "spark"),
            (0.022, 0.55, 20, "heart"),
            (0.30, 0.975, 18, "spark"),
            (0.72, 0.97, 20, "heart"),
        )
        for fx, fy, size, kind in spots:
            cx, cy = fx * WIDTH * SCALE, fy * self.height * SCALE
            shape = _spark_points if kind == "spark" else _heart_points
            self.back.polygon(shape(cx, cy, size * SCALE), fill=SPECKLE)

    def panel(self, box):
        """A frosted rounded panel that groups a column of seats."""
        from PIL import Image, ImageDraw

        layer = Image.new("RGBA", self.backdrop.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle(
            tuple(v * SCALE for v in box), radius=30 * SCALE, fill=PANEL
        )
        self.backdrop.alpha_composite(layer)
        self.back = ImageDraw.Draw(self.backdrop)

    # ----- Seats -----

    def text(self, xy, text, size, fill, anchor="lm", weight=MEDIUM):
        self.draw.text(
            (xy[0] * SCALE, xy[1] * SCALE),
            text,
            font=_font(size, weight),
            fill=fill,
            anchor=anchor,
        )

    def width(self, text, size, weight=MEDIUM) -> float:
        return _font(size, weight).getlength(text) / SCALE

    def pill(self, box, fill=None, outline=None, line=0, shadow=False):
        x0, y0, x1, y1 = (v * SCALE for v in box)
        radius = (y1 - y0) / 2
        if shadow:
            drop = 5 * SCALE
            self.shade.rounded_rectangle(
                (x0 + 2 * SCALE, y0 + drop, x1 - 2 * SCALE, y1 + drop),
                radius=radius,
                fill=SHADOW,
            )
        self.draw.rounded_rectangle(
            (x0, y0, x1, y1),
            radius=radius,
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
        self.draw.polygon(
            _heart_points(cx * SCALE, cy * SCALE, size * SCALE), fill=fill
        )

    def icon(self, name, cx, cy, size) -> bool:
        icon = _icon(name, size * SCALE)
        if icon is None:
            return False
        corner = (int((cx - size / 2) * SCALE), int((cy - size / 2) * SCALE))
        self.image.alpha_composite(icon, corner)
        return True

    def photo(self, data: bytes, cx, cy, size) -> bool:
        photo = _round_photo(data, int(size * SCALE))
        if photo is None:
            return False
        corner = (int((cx - size / 2) * SCALE), int((cy - size / 2) * SCALE))
        self.image.alpha_composite(photo, corner)
        return True

    def png(self) -> bytes:
        from PIL import Image, ImageFilter

        soft = self.shadows.filter(ImageFilter.GaussianBlur(7 * SCALE))
        final = Image.alpha_composite(self.backdrop, soft)
        final = Image.alpha_composite(final, self.image).convert("RGB")
        final = final.resize((WIDTH, final.height // SCALE), Image.LANCZOS)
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
    photo: bytes | None = None,
):
    """One taken seat: who it is, and a ring when picked.

    The circle is the member's profile picture when `photo` holds one, and
    their initials on a pastel circle otherwise. `badge` names their class
    icon, pinned to the corner of the circle. `character` is the character
    they are bringing; when it is not simply their Discord name it is printed
    under it, since that is the name a raid leader invites in game.
    """
    x0, y0, x1, y1 = box
    canvas.pill(box, fill=WHITE, shadow=True)
    if picked:
        canvas.pill(box, outline=ROSE, line=4)
    cy = (y0 + y1) / 2
    cx = x0 + PILL_H / 2
    name = _clean(signup["display_name"]) or "?"
    radius = PILL_H / 2 - 6
    if not (photo and canvas.photo(photo, cx, cy, radius * 2)):
        circle, ink = AVATARS[signup["user_id"] % len(AVATARS)]
        canvas.circle(cx, cy, radius, circle)
        initials = _initials(name)
        if initials:
            canvas.text((cx, cy), initials, T_INITIALS, ink, anchor="mm", weight=BOLD)
        else:
            canvas.heart(cx, cy + 1, 26, ink)
    if badge and _icon(badge, 8) is not None:
        # The class, pinned to the corner of the circle like a status dot.
        bx, by = cx + radius * 0.72, cy + radius * 0.72
        canvas.circle(bx, by, 15, WHITE)
        canvas.icon(badge, bx, by, 23)

    right = x1 - 16
    if role_icon:
        canvas.icon(role_icon, x1 - 34, cy, 36)
        right = x1 - 60
    left = x0 + PILL_H + 4
    room = (right - left) * SCALE
    weight = BOLD if picked else MEDIUM
    character = _clean(character or "")
    if character and character.casefold() != name.casefold():
        label = _fit(prefix + name, _font(T_NAME_SMALL, weight), room)
        canvas.text((left, cy - 12), label, T_NAME_SMALL, INK, weight=weight)
        below = _fit(character, _font(T_CHARACTER, REGULAR), room)
        canvas.text((left, cy + 16), below, T_CHARACTER, INK_SOFT, weight=REGULAR)
    else:
        label = _fit(prefix + name, _font(T_NAME, weight), room)
        canvas.text((left, cy - 1), label, T_NAME, INK, weight=weight)


def _open_seat(canvas, box, label: str):
    x0, y0, x1, y1 = box
    canvas.dotted_pill(box, ROSE_SOFT)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    width = canvas.width(label, T_OPEN)
    canvas.heart(cx - width / 2 - 16, cy + 1, 22, ROSE_SOFT)
    canvas.text((cx - width / 2 + 2, cy - 1), label, T_OPEN, INK_SOFT)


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
    avatars: dict | None = None,
    max_waitlist: int = MAX_WAITLIST,
) -> bytes:
    """The seat chart as PNG bytes.

    `signups` rows need `user_id`, `role` and `display_name`. `labels` holds
    the words to print: one per role, plus "party", "waiting", "open",
    "seated" (with {n} and {size}) and "more" (with {n}).

    `title=None` leaves the title row out, for the event post, whose embed
    already carries the name. Per user id: `classes` gives the class, drawn
    as a badge on the seat; `characters` the character they are bringing,
    printed under their name; `avatars` their profile picture as image
    bytes. `max_waitlist` is how many waiting members are drawn before the
    rest become a count.
    """
    classes = classes or {}
    characters = characters or {}
    avatars = avatars or {}

    def extras(s) -> dict:
        return {
            "badge": class_icon(classes.get(s["user_id"])),
            "character": characters.get(s["user_id"]),
            "photo": avatars.get(s["user_id"]),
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
    more_h = 36 if len(waitlist) > max_waitlist else 0

    header_h = 78 if title is not None else 0
    head = 60  # a panel's heading
    party_h = PANEL_PAD + head + party_rows * step - 10 + PANEL_PAD
    wait_h = PANEL_PAD + head + wait_rows * step - 10 + more_h + PANEL_PAD
    height = PAD + header_h + party_h + PAD
    if waitlist:
        height += GAP + wait_h
    canvas = _Canvas(int(height))
    canvas.speckle()

    # ----- Title -----
    if title is not None:
        y = PAD + 28
        canvas.heart(PAD + 22, y + 1, 34, ROSE)
        seated = labels["seated"].format(n=len(party), size=seats)
        seated_w = canvas.width(seated, T_NOTE)
        room = (inner - 56 - seated_w - 24) * SCALE
        name = _fit(_clean(title) or "…", _font(T_TITLE, BOLD), room)
        canvas.text((PAD + 50, y), name, T_TITLE, INK, weight=BOLD)
        canvas.text((WIDTH - PAD - 6, y + 4), seated, T_NOTE, INK_SOFT, anchor="rm")
    top = PAD + header_h

    def grid(col: int, row: int, base: float, columns: int):
        """A seat's box inside a full-width panel of `columns` columns."""
        width = (inner - 2 * PANEL_PAD - (columns - 1) * GAP) / columns
        x0 = PAD + PANEL_PAD + col * (width + GAP)
        y0 = base + row * step
        return (x0, y0, x0 + width, y0 + PILL_H)

    # ----- The party -----
    if slots is not None:
        col_w = (inner - 2 * GAP) / 3
        for col, role in enumerate(ROLES):
            members = [s for s in party if s["role"] == role]
            x0 = PAD + col * (col_w + GAP)
            canvas.panel((x0, top, x0 + col_w, top + party_h))
            heading = f"{labels[role]} {len(members)}/{slots[role]}"
            heading_w = canvas.width(heading, T_HEAD, BOLD)
            cx = x0 + col_w / 2
            canvas.icon(role, cx - heading_w / 2 - 22, top + PANEL_PAD + 26, 38)
            canvas.text(
                (cx - heading_w / 2 + 4, top + PANEL_PAD + 25),
                heading,
                T_HEAD,
                INK,
                weight=BOLD,
            )
            for row in range(slots[role]):
                y0 = top + PANEL_PAD + head + row * step
                seat = (x0 + PANEL_PAD, y0, x0 + col_w - PANEL_PAD, y0 + PILL_H)
                if row < len(members):
                    s = members[row]
                    _seat(canvas, seat, s, s["user_id"] == selected, **extras(s))
                else:
                    _open_seat(canvas, seat, labels["open"])
    else:
        canvas.panel((PAD, top, PAD + inner, top + party_h))
        heading = f"{labels['party']} {len(party)}/{size}"
        canvas.text(
            (PAD + PANEL_PAD + 10, top + PANEL_PAD + 25),
            heading,
            T_HEAD,
            INK,
            weight=BOLD,
        )
        for index in range(party_rows * WIDE_COLUMNS):
            seat = grid(
                index % WIDE_COLUMNS,
                index // WIDE_COLUMNS,
                top + PANEL_PAD + head,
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
        base = top + party_h + GAP
        canvas.panel((PAD, base, PAD + inner, base + wait_h))
        canvas.text(
            (PAD + PANEL_PAD + 10, base + PANEL_PAD + 25),
            f"{labels['waiting']} {len(waitlist)}",
            T_HEAD,
            INK,
            weight=BOLD,
        )
        for index, s in enumerate(shown_wait):
            seat = grid(
                index % WIDE_COLUMNS,
                index // WIDE_COLUMNS,
                base + PANEL_PAD + head,
                WIDE_COLUMNS,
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
        if more_h:
            more = labels["more"].format(n=len(waitlist) - max_waitlist)
            y = base + PANEL_PAD + head + wait_rows * step + 10
            canvas.text((PAD + PANEL_PAD + 10, y), more, T_NOTE, INK_SOFT)

    return canvas.png()
