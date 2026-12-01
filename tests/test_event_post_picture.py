"""The main event post shows its party as a seat chart, and falls back to the
text lists whenever the picture cannot be drawn or sent. Run: pytest
"""

import asyncio
import io
from types import SimpleNamespace

import discord
import pytest
from PIL import Image

from bot import config, views_common
from bot.logic import COMPO_OPEN, COMPO_STANDARD, COMPO_SUPPORT
from bot.utils import seatchart
from bot.views import SignupView
from bot.views_common import deliver_event_post, event_post
from tests.test_checkin_autofill import EVENT_ID
from tests.test_checkin_autofill import _run as run_world
from tests.test_seat_chart import LABELS, s

EVENT = {
    "message_id": 9,
    "channel_id": 2,
    "guild_id": 1,
    "creator_id": 4,
    "creator_name": "Seia",
    "title": "Ludra Monday [Normal]",
    "activity": "Raid",
    "description": None,
    "compo": COMPO_SUPPORT,
    "size": 10,
    "starts_at": 1_800_000_000,
    "status": "open",
    "groups": 1,
}
ROSTER = [s(10, "tank", "Seia"), s(11, "heal", "Lux"), s(12, "dps", "Sushi")]


def post(event=EVENT, signups=ROSTER, **kwargs):
    return asyncio.run(event_post(event, signups, {}, "en", **kwargs))


# ----- What the post is made of -----


def test_a_live_event_shows_its_party_as_a_picture():
    preferred, text = post()
    (file,) = preferred["attachments"]
    embed = preferred["embed"]
    assert embed.image.url == f"attachment://{file.filename}"
    assert file.fp.read(4) == b"\x89PNG"
    # The picture replaces the lists; everything a picture can't do stays text.
    assert embed.fields == []
    assert "Ludra Monday [Normal]" in embed.title
    assert "<t:1800000000:F>" in embed.description  # each viewer's own timezone
    assert "Still looking for:" in embed.description
    assert "Created by Seia" in embed.footer.text
    # The fallback is the same post with the lists, and drops the picture.
    assert text["attachments"] == []
    assert [f.name for f in text["embed"].fields] == [
        "🛡️ Tank (1/2)",
        "💚 Support (1/4)",
        "🗡️ DPS (1/4)",
    ]


def test_creating_the_post_sends_the_picture_as_a_file():
    preferred, text = post(first=True)
    assert "attachments" not in preferred and "attachments" not in text
    assert preferred["embed"].image.url == f"attachment://{preferred['file'].filename}"


def test_the_chart_on_the_post_has_no_title_row_of_its_own():
    with_title = seatchart.render("x", COMPO_SUPPORT, 10, ROSTER, None, LABELS)
    without = seatchart.render(None, COMPO_SUPPORT, 10, ROSTER, None, LABELS)
    tall, short = (Image.open(io.BytesIO(png)).height for png in (with_title, without))
    assert short < tall


def test_a_registered_class_is_drawn_on_the_seat():
    plain = seatchart.render(None, COMPO_SUPPORT, 10, ROSTER, None, LABELS)
    badges = seatchart.render(
        None, COMPO_SUPPORT, 10, ROSTER, None, LABELS, classes={12: "Spiritmaster"}
    )
    unknown = seatchart.render(
        None, COMPO_SUPPORT, 10, ROSTER, None, LABELS, classes={12: "No Such Class"}
    )
    assert badges != plain
    assert unknown == plain  # falls back to initials
    assert seatchart.class_icon("Fist Fighter") == "fistfighter"
    assert seatchart.class_icon(None) is None


def test_the_character_a_member_brings_is_printed_under_their_name():
    # Raid leaders invite in game by character name, so the post must show it.
    def chart(characters):
        return seatchart.render(
            None, COMPO_SUPPORT, 10, ROSTER, None, LABELS, characters=characters
        )

    plain = chart({})
    assert chart({12: "Nyxara"}) != plain
    assert chart({12: "sushi"}) == plain  # same as their Discord name: once is enough
    assert chart({12: None}) == plain
    assert chart({12: "🐰"}) == plain  # nothing drawable in it


def test_the_post_takes_class_and_character_from_the_sign_up():
    rows = [
        {**s(10, "tank", "Seia"), "char_class": "Templar", "char_name": "Aegis"},
        {**s(11, "heal", "Lux")},  # no character picked: falls back to their main
        {"user_id": 12, "role": "dps", "display_name": "Sushi"},  # an older row
    ]
    classes, characters = views_common.seat_details(rows, {11: "Chanter"})
    assert classes == {10: "Templar", 11: "Chanter", 12: None}
    assert characters == {10: "Aegis", 11: None, 12: None}


def test_the_open_party_of_25_gets_a_picture():
    learning = {**EVENT, "title": "Ludra Learning List", "compo": COMPO_OPEN}
    learning["size"] = 25
    crowd = [s(u, "dps") for u in range(1, 31)]
    preferred, text = post(learning, crowd)
    assert text is not None and len(preferred["attachments"]) == 1


def test_players_far_down_the_waitlist_are_still_drawn():
    standard = {**EVENT, "compo": COMPO_STANDARD, "size": 5}
    crowd = [s(u, "tank") for u in range(1, 20)]  # 1 seated, 18 waiting
    few = seatchart.render(None, COMPO_STANDARD, 5, crowd, None, LABELS)
    many = seatchart.render(
        None, COMPO_STANDARD, 5, crowd, None, LABELS, max_waitlist=20
    )
    assert Image.open(io.BytesIO(many)).height > Image.open(io.BytesIO(few)).height
    assert views_common.POST_WAITLIST == 20
    assert post(standard, crowd)[1] is not None


# ----- When there is no picture -----


@pytest.mark.parametrize("status", ["cancelled", "done"])
def test_a_finished_event_goes_back_to_text_and_drops_the_picture(status):
    preferred, text = post({**EVENT, "status": status})
    assert text is None
    assert preferred["attachments"] == []
    assert preferred["embed"].image.url is None


def test_a_siege_in_groups_stays_text():
    siege = {**EVENT, "compo": COMPO_OPEN, "size": 20, "groups": 2}
    preferred, text = post(siege)
    assert text is None and preferred["attachments"] == []
    assert len(preferred["embed"].fields) == 2


def test_a_party_too_big_to_draw_stays_text():
    huge = {**EVENT, "compo": COMPO_OPEN, "size": 60}
    assert post(huge)[1] is not None  # 3 seated and "57 open" still fits
    packed = [s(u, "dps") for u in range(1, 61)]
    assert post(huge, packed)[1] is None  # 60 seated does not


def test_the_switch_turns_pictures_off(monkeypatch):
    monkeypatch.setattr(config, "EVENT_PICTURES", False)
    preferred, text = post()
    assert text is None and preferred["attachments"] == []
    assert preferred["embed"].fields


def test_a_drawing_error_leaves_the_text_post(monkeypatch):
    def boom(*_args, **_kwargs):
        raise ImportError("No module named 'PIL'")

    monkeypatch.setattr(views_common.seatchart, "render", boom)
    preferred, text = post()
    assert text is None and preferred["embed"].fields


# ----- Sending it -----


def _forbidden():
    response = SimpleNamespace(status=403, reason="Forbidden")
    return discord.Forbidden(response, "Missing Permissions")


def test_a_refused_picture_is_sent_again_as_text():
    calls = []

    async def edit(**kwargs):
        calls.append(kwargs)
        if kwargs.get("attachments"):
            raise _forbidden()  # no permission to attach files in this channel
        return "ok"

    result = asyncio.run(
        deliver_event_post(edit, EVENT, ROSTER, {}, "en", view="the buttons")
    )
    assert result == "ok"
    first, second = calls
    assert first["attachments"] and first["view"] == "the buttons"
    assert second["attachments"] == [] and second["view"] == "the buttons"
    assert second["embed"].fields and second["embed"].image.url is None


def test_a_refusal_of_the_text_post_is_not_hidden():
    async def edit(**_kwargs):
        raise _forbidden()

    with pytest.raises(discord.Forbidden):
        asyncio.run(
            deliver_event_post(edit, {**EVENT, "status": "cancelled"}, ROSTER, {}, "en")
        )


def test_a_new_post_refused_with_its_picture_is_sent_as_text():
    calls = []

    async def send(**kwargs):
        calls.append(kwargs)
        if "file" in kwargs:
            raise _forbidden()
        return "message"

    result = asyncio.run(
        deliver_event_post(send, EVENT, [], None, "en", first=True, content=None)
    )
    assert result == "message"
    assert "file" in calls[0] and "file" not in calls[1]
    assert "attachments" not in calls[1]


def test_redrawing_the_post_always_replaces_or_clears_the_picture(monkeypatch):
    edits = []

    class Message:
        async def edit(self, **kwargs):
            edits.append(kwargs)

    channel = SimpleNamespace(get_partial_message=lambda _id: Message())
    rows = {"open": {**EVENT}, "cancelled": {**EVENT, "status": "cancelled"}}

    async def go(event):
        db = SimpleNamespace()

        async def get_signups(_id):
            return ROSTER

        async def get_main_classes(_guild, _ids):
            return {}

        async def get_settings(_guild):
            return None

        db.get_signups, db.get_main_classes = get_signups, get_main_classes
        db.get_settings = get_settings
        client = SimpleNamespace(
            db=db, get_guild=lambda _id: None, get_channel=lambda _id: channel
        )
        await views_common.refresh_event_message(client, event)

    asyncio.run(go(rows["open"]))
    asyncio.run(go(rows["cancelled"]))
    assert len(edits[0]["attachments"]) == 1
    assert edits[1]["attachments"] == []  # never a stranded picture


# ----- Switching role just moves the seat -----


def test_switching_role_with_a_free_seat_moves_live_without_a_reply(
    tmp_path, monkeypatch
):
    async def scenario(w):
        await w.event([(1, "dps")], compo=COMPO_STANDARD, size=5, starts_in=60 * 60)
        interaction = w._interaction(1, EVENT_ID)
        await SignupView("en").tank_button.callback(interaction)
        return interaction, await w.db.get_signup(EVENT_ID, 1), w

    interaction, signup, w = run_world(tmp_path, monkeypatch, scenario)
    assert signup["role"] == "tank"
    assert interaction.private == [] and interaction.public == []
    assert interaction.response.private == []  # no "you're in" message
    (edit,) = interaction.response.edits  # the post itself was redrawn in place
    assert edit["embed"].image.url.startswith("attachment://party-")
    assert len(edit["attachments"]) == 1
    assert w.redrawn == []  # one edit, not a reply plus a second redraw


def test_switching_into_a_full_role_still_tells_the_member(tmp_path, monkeypatch):
    async def scenario(w):
        await w.event(
            [(1, "dps"), (2, "tank")], compo=COMPO_STANDARD, size=5, starts_in=3600
        )
        interaction = w._interaction(1, EVENT_ID)
        await SignupView("en").tank_button.callback(interaction)
        return interaction, w

    interaction, w = run_world(tmp_path, monkeypatch, scenario)
    assert interaction.response.edits == []
    (reply,) = interaction.response.private
    assert "waitlist" in reply
    assert w.redrawn == [EVENT_ID]


def test_a_first_sign_up_still_gets_its_confirmation(tmp_path, monkeypatch):
    async def scenario(w):
        await w.event([], compo=COMPO_STANDARD, size=5, starts_in=3600)
        interaction = w._interaction(1, EVENT_ID)
        await SignupView("en").dps_button.callback(interaction)
        return interaction

    interaction = run_world(tmp_path, monkeypatch, scenario)
    assert interaction.response.edits == []
    assert "you're in as" in interaction.response.private[0]


# ----- Profile pictures -----


class _Asset:
    def __init__(self, key, data=b"png-bytes", fail=False, slow=False):
        self.key, self.data, self.fail, self.slow, self.reads = key, data, fail, slow, 0

    def replace(self, **_kwargs):
        return self

    async def read(self):
        self.reads += 1
        if self.slow:
            await asyncio.sleep(5)
        if self.fail:
            raise _forbidden()
        return self.data


def _client(assets: dict):
    members = {uid: SimpleNamespace(display_avatar=a) for uid, a in assets.items()}
    guild = SimpleNamespace(get_member=members.get)
    return SimpleNamespace(get_guild=lambda _id: guild)


def test_pictures_are_fetched_once_and_then_remembered(monkeypatch):
    monkeypatch.setattr(views_common, "_AVATARS", {})
    asset = _Asset("avatar-10")
    client = _client({10: asset})

    async def go():
        first = await views_common.fetch_avatars(client, 1, [10, 11])
        second = await views_common.fetch_avatars(client, 1, [10])
        return first, second

    first, second = asyncio.run(go())
    assert first == {10: b"png-bytes"}  # 11 is not in the server any more
    assert second == first and asset.reads == 1


def test_a_failed_or_slow_picture_is_just_left_out(monkeypatch):
    monkeypatch.setattr(views_common, "_AVATARS", {})
    monkeypatch.setattr(views_common, "AVATAR_BUDGET_S", 0.05)
    client = _client(
        {10: _Asset("a"), 11: _Asset("b", fail=True), 12: _Asset("c", slow=True)}
    )
    found = asyncio.run(views_common.fetch_avatars(client, 1, [10, 11, 12]))
    assert found == {10: b"png-bytes"}


def test_no_client_or_unknown_server_means_no_pictures():
    assert asyncio.run(views_common.fetch_avatars(None, 1, [10])) == {}
    nowhere = SimpleNamespace(get_guild=lambda _id: None)
    assert asyncio.run(views_common.fetch_avatars(nowhere, 1, [10])) == {}


def test_the_post_hands_the_pictures_to_the_chart(monkeypatch):
    monkeypatch.setattr(views_common, "_AVATARS", {})
    seen = {}
    real = seatchart.render

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(views_common.seatchart, "render", spy)
    client = _client({10: _Asset("avatar-10", data=b"not really a png")})
    preferred, _text = asyncio.run(
        event_post({**EVENT, "guild_id": 1}, ROSTER, {}, "en", client=client)
    )
    assert seen["avatars"] == {10: b"not really a png"}
    assert len(preferred["attachments"]) == 1  # a bad picture never stops the post
