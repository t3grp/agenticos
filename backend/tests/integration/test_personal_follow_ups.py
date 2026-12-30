"""What a person said they would do, asked of real PostgreSQL rows.

What is asserted is what the person would notice: only their own words in chats only
they can read are kept, each is read once, a check-in is said once and before it is
due, and what they settle stays settled.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, update

from app.core.exceptions import NotFoundError
from app.core.permissions import AuthContext
from app.db.models.conversation import Conversation, Message
from app.db.models.conversation_share import ConversationShare
from app.db.models.notification import Notification
from app.db.models.overview import OverviewPlacement, OverviewProfile
from app.db.models.personal_follow_up import PersonalFollowUp
from app.db.models.project import Project
from app.repositories import conversation as conversation_repo
from app.repositories import personal_follow_up as follow_up_repo
from app.services.overview import OverviewService
from app.services.personal_data import PersonalDataService
from app.services.proactive import ProactiveService, _follow_ups
from app.services.proactive._follow_ups import (
    ChangedFollowUp,
    FollowUpReading,
    FoundFollowUp,
)
from app.services.proactive._overview import OverviewLook
from app.services.proactive._thinker import ProactiveThinker
from tests.integration.test_overview import Seed, seed  # noqa: F401 - the fixture they share

pytestmark = pytest.mark.anyio

PROMISE = "Thanks. I'll send Priya the numbers by Friday."


class Reading:
    """Stands in for the one model call, answering from what it was shown."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.shown: list[dict[str, Any]] = []
        self.answer: Callable[[dict[str, Any]], Any] = lambda _shown: FollowUpReading(
            found=[], changed=[]
        )
        self.allowed = True
        self.sorting = "on"
        outer = self

        async def think(_self: ProactiveThinker, _ctx: AuthContext, **asked: Any) -> Any:
            assert asked["feature"] == "overview"
            assert asked["keep_messages"] is False
            if asked["output_type"] is not FollowUpReading:
                return None
            outer.shown.append(json.loads(asked["prompt"]))
            return outer.answer(outer.shown[-1])

        async def allowance(_self: ProactiveThinker, _ctx: AuthContext, _feature: str) -> Any:
            return uuid4() if outer.allowed else None

        async def sorting(_self: OverviewService, _ctx: AuthContext) -> str:
            return outer.sorting

        monkeypatch.setattr(OverviewService, "sorting", sorting)
        monkeypatch.setattr(ProactiveThinker, "think", think)
        monkeypatch.setattr(ProactiveThinker, "allowance", allowance)

    def finds(self, quote: str = "I'll send Priya the numbers", **values: Any) -> None:
        found = FoundFollowUp(
            **{
                "message": 1,
                "quote": quote,
                "title": "Send Priya the numbers",
                "due": None,
                "offer": "I can draft the email.",
                **values,
            }
        )
        self.answer = lambda _shown: FollowUpReading(found=[found], changed=[])

    def changes(self, **values: Any) -> None:
        change = ChangedFollowUp(**{"follow_up": 1, "message": 1, "due": None, **values})
        self.answer = lambda _shown: FollowUpReading(found=[], changed=[change])

    @property
    def texts(self) -> list[str]:
        return [message["text"] for shown in self.shown for message in shown["messages"]]


@pytest.fixture
def reading(monkeypatch: pytest.MonkeyPatch) -> Reading:
    return Reading(monkeypatch)


@pytest.fixture
async def page(seed: Seed) -> Seed:  # noqa: F811
    await OverviewService(seed.db).open(seed.ctx)
    # Grouping had its turn a moment ago, so a look that is due is due for a follow-up.
    await seed.db.execute(update(OverviewProfile).values(sorted_at=datetime.now(UTC)))
    return seed


async def _says(
    seed: Seed,  # noqa: F811
    text: str = PROMISE,
    *,
    chat: UUID | None = None,
    ago: timedelta = timedelta(minutes=5),
    status: str = "completed",
) -> UUID:
    """The person writes in a chat of theirs, and an agent answers. Returns the chat."""
    chat = chat or await seed.chat("Quarter end")
    run = await seed.run(chat, status)
    # The input edge let it through: the run went on to ask a model.
    run.input_tokens = 10
    message = await conversation_repo.create_message(
        seed.db, conversation_id=chat, role="user", content=text
    )
    message.run_id = run.id
    message.created_at = datetime.now(UTC) - ago
    await seed.db.flush()
    return chat


async def _look(seed: Seed) -> None:  # noqa: F811
    await seed.db.execute(update(OverviewProfile).values(followed_at=None))
    await OverviewLook(seed.db).look(seed.organization.id, seed.user.id)


async def _due(seed: Seed) -> bool:  # noqa: F811
    return await OverviewLook(seed.db).due(
        seed.organization.id, seed.user.id, now=datetime.now(UTC)
    )


async def _kept(seed: Seed) -> list[PersonalFollowUp]:  # noqa: F811
    return list(
        await seed.db.scalars(
            select(PersonalFollowUp)
            .order_by(PersonalFollowUp.created_at, PersonalFollowUp.title)
            .execution_options(populate_existing=True)
        )
    )


async def _time_comes(seed: Seed) -> None:  # noqa: F811
    await seed.db.execute(
        update(PersonalFollowUp).values(remind_at=datetime.now(UTC) - timedelta(minutes=1))
    )


class TestReading:
    async def test_a_promise_is_kept_with_their_words_and_read_once(
        self, page: Seed, reading: Reading
    ) -> None:
        page.user.time_zone = "Asia/Singapore"
        chat = await _says(page)
        due = (datetime.now(UTC) + timedelta(days=4)).date().isoformat()
        reading.finds(due=due)
        assert await _due(page)

        await _look(page)

        (row,) = await _kept(page)
        assert (row.title, row.quote) == ("Send Priya the numbers", "I'll send Priya the numbers")
        assert (row.conversation_id, row.status, row.is_all_day) == (chat, "open", True)
        assert row.due_at is not None and row.remind_at is not None
        assert row.said_at < row.remind_at < row.due_at
        assert str(page.user.id) in repr(row) and "Priya" not in repr(row)
        (item,) = (await OverviewService(page.db).read(page.ctx)).follow_ups
        assert (item.id, item.offer) == (row.id, "I can draft the email.")
        profile = await page.db.get(
            OverviewProfile, (page.organization.id, page.user.id), populate_existing=True
        )
        assert profile is not None and profile.follow_failures == 0

        await _look(page)
        assert reading.texts == [PROMISE]
        assert not await _due(page)

    async def test_the_model_is_told_when_each_was_written_and_what_is_kept(
        self, page: Seed, reading: Reading
    ) -> None:
        page.user.time_zone = "Asia/Singapore"
        page.user.locale = "pl"
        await _says(page)
        reading.finds()
        await _look(page)
        await _says(page, "Also, I'll book the room.")

        await _look(page)

        shown = reading.shown[-1]
        assert shown["language"] == "Polish"
        assert shown["open"] == [
            {"number": 1, "title": "Send Priya the numbers", "due": None, "asked_about": False}
        ]
        assert [message["text"] for message in shown["messages"]] == ["Also, I'll book the room."]
        assert shown["messages"][0]["written"].split()[0].endswith("day")

    async def test_only_their_own_words_in_chats_only_they_can_read(
        self, page: Seed, reading: Reading
    ) -> None:
        await _says(page, "Mine.")
        shared = await _says(page, "Shared.")
        page.db.add(
            ConversationShare(
                id=uuid4(),
                conversation_id=shared,
                shared_by=page.user.id,
                share_token=uuid4().hex,
            )
        )
        project = Project(
            id=uuid4(),
            organization_id=page.organization.id,
            owner_user_id=page.user.id,
            name="Launch",
        )
        page.db.add(project)
        await page.db.flush()
        for text, values in (
            ("In a project.", {"project_id": project.id}),
            ("In a room.", {"room_visibility": "private"}),
            ("Put away.", {"is_archived": True}),
            ("By a routine.", {"origin": "routine"}),
        ):
            chat = await _says(page, text)
            await page.db.execute(
                update(Conversation).where(Conversation.id == chat).values(**values)
            )
        task = await page.task("Delegated", "completed")
        await _says(page, "Written by an agent.", chat=task)
        await _says(page, "Long ago.", ago=timedelta(days=5))

        await _look(page)

        assert reading.texts == ["Mine."]

    async def test_a_chat_is_read_once_it_goes_quiet(self, page: Seed, reading: Reading) -> None:
        fresh = await _says(page, "Just now.", ago=timedelta(seconds=10))
        busy = await _says(page, "Being answered.", status="running")
        assert not await _due(page)
        await page.db.execute(
            update(Message)
            .where(Message.conversation_id == fresh)
            .values(created_at=datetime.now(UTC) - timedelta(minutes=3))
        )

        await _look(page)

        assert reading.texts == ["Just now."]
        assert busy not in set(await page.db.scalars(select(OverviewPlacement.conversation_id)))

    async def test_a_long_backlog_is_read_in_parts(
        self, page: Seed, reading: Reading, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_follow_ups, "MAX_MESSAGES", 2)
        chat = await _says(page, "One.")
        await _says(page, "Two.", chat=chat)
        await _says(page, "Three.", chat=chat)
        await _says(page, "Four.", chat=chat)
        await _look(page)
        assert reading.texts == ["One.", "Two."]
        await _look(page)
        assert reading.texts == ["One.", "Two.", "Three.", "Four."]

    async def test_what_a_guardrail_refused_is_passed_over(
        self, page: Seed, reading: Reading
    ) -> None:
        chat = await _says(page)
        await page.db.execute(
            update(Message).where(Message.conversation_id == chat).values(guardrail_refused=True)
        )
        await _look(page)
        assert reading.shown == []
        assert not await _due(page), "it is not looked at again every few minutes"

    async def test_nothing_the_person_did_not_write_is_kept(
        self, page: Seed, reading: Reading
    ) -> None:
        await _says(page)
        for wrong in (
            {"quote": "I'll pay the invoice"},
            {"quote": "  "},
            {"message": 7},
            {"title": " \x00 "},
        ):
            await page.db.execute(update(OverviewPlacement).values(followed_to=None))
            reading.finds(**wrong)
            await _look(page)
        assert await _kept(page) == []
        assert len(reading.shown) == 4

    async def test_a_long_answer_is_cut_to_fit(self, page: Seed, reading: Reading) -> None:
        words = "I'll send " + "x" * 600
        await _says(page, words)
        reading.finds(quote=words, title="Send " + "y" * 300, offer="I can " + "z" * 300)
        await _look(page)
        (row,) = await _kept(page)
        assert (len(row.quote), len(row.title), len(row.offer)) == (400, 120, 200)
        assert row.title.endswith("…")

    async def test_a_copy_of_a_chat_does_not_repeat_it(self, page: Seed, reading: Reading) -> None:
        chat = await _says(page)
        reading.finds()
        await _look(page)
        copy = await _says(page)
        original = await page.db.scalar(
            select(Message.created_at).where(Message.conversation_id == chat)
        )
        await page.db.execute(
            update(Message).where(Message.conversation_id == copy).values(created_at=original)
        )
        await _look(page)
        assert len(reading.shown) == 2
        assert len(await _kept(page)) == 1

    async def test_an_edit_while_the_model_reads_drops_the_answer(
        self, page: Seed, reading: Reading, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _says(page)
        reading.finds()

        async def edited(*_args: Any) -> set[UUID]:
            return set()

        monkeypatch.setattr(follow_up_repo, "still_said", edited)
        await _look(page)
        assert await _kept(page) == []

    async def test_words_changed_or_shared_no_longer_stand(self, page: Seed) -> None:
        chat = await _says(page)
        message_id = await page.db.scalar(select(Message.id).where(Message.conversation_id == chat))
        assert message_id is not None
        assert await follow_up_repo.still_said(page.db, {message_id: PROMISE}) == {message_id}
        assert await follow_up_repo.still_said(page.db, {message_id: "Else"}) == set()

    async def test_an_erasure_keeps_what_came_before_it_out(
        self, page: Seed, reading: Reading, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await _says(page)
        reading.finds()

        async def erased(*_args: Any, **_values: Any) -> bool:
            return True

        monkeypatch.setattr(_follow_ups.audit_log_repo, "memory_erased_since", erased)
        await _look(page)
        assert len(reading.shown) == 1 and await _kept(page) == []

        await page.db.execute(update(OverviewPlacement).values(followed_to=None))

        async def just_now(*_args: Any, **_values: Any) -> datetime:
            return datetime.now(UTC)

        monkeypatch.setattr(_follow_ups.audit_log_repo, "latest_memory_erasure", just_now)
        await _look(page)
        assert len(reading.shown) == 1, "what they had forgotten is not read again"

    async def test_nothing_is_read_while_it_is_off_or_past_a_limit(
        self, page: Seed, reading: Reading
    ) -> None:
        await _says(page)
        reading.sorting = "off"
        assert not await _due(page)
        await _look(page)
        reading.sorting, reading.allowed = "on", False
        assert not await _due(page)
        await _look(page)
        assert reading.shown == []

    async def test_a_call_that_fails_waits_longer_each_time(
        self, page: Seed, reading: Reading
    ) -> None:
        await _says(page)
        reading.answer = lambda _shown: None
        await _look(page)
        await page.db.execute(
            update(OverviewProfile).values(followed_at=datetime.now(UTC) - timedelta(minutes=15))
        )
        assert not await _due(page), "one failure doubles the ten minutes"
        await page.db.execute(
            update(OverviewProfile).values(followed_at=datetime.now(UTC) - timedelta(minutes=25))
        )
        assert await _due(page)

    async def test_without_a_starter_agent_nothing_is_asked(
        self, page: Seed, reading: Reading
    ) -> None:
        await _says(page)
        page.agent.slug = "renamed"
        await page.db.flush()
        await _look(page)
        assert reading.shown == []


class TestChanging:
    @pytest.fixture
    async def kept(self, page: Seed, reading: Reading) -> Seed:
        await _says(page)
        reading.finds()
        await _look(page)
        return page

    @pytest.mark.parametrize(("now", "status"), [("done", "done"), ("dropped", "dismissed")])
    async def test_they_say_it_is_settled(
        self, kept: Seed, reading: Reading, now: str, status: str
    ) -> None:
        await _says(kept, "Priya has the numbers now.")
        reading.changes(now=now, quote="Priya has the numbers")
        await _look(kept)
        (row,) = await _kept(kept)
        assert row.status == status and row.settled_at is not None
        assert (await OverviewService(kept.db).read(kept.ctx)).follow_ups == []

        await _says(kept, "Something else.")
        await _look(kept)
        assert reading.shown[-1]["open"] == []
        assert reading.shown[-1]["settled"] == ["Send Priya the numbers"]

    async def test_they_move_it(self, kept: Seed, reading: Reading) -> None:
        await _says(kept, "The numbers can wait until next Friday.")
        reading.changes(now="moved", quote="can wait", due="whenever")
        await _look(kept)
        assert (await _kept(kept))[0].due_at is None

        await kept.db.execute(update(OverviewPlacement).values(followed_to=None))
        later = (datetime.now(UTC) + timedelta(days=9)).replace(second=0, microsecond=0)
        reading.changes(
            now="moved", quote="can wait", message=2, due=later.strftime("%Y-%m-%dT%H:%M")
        )
        await _look(kept)
        (row,) = await _kept(kept)
        assert row.due_at == later and row.status == "open"
        assert row.remind_at is not None and row.remind_at < later

    async def test_a_change_without_their_words_or_an_open_one_is_ignored(
        self, kept: Seed, reading: Reading
    ) -> None:
        for wrong in ({"quote": "I sent it"}, {"quote": "Hello", "follow_up": 9}):
            await _says(kept, "Hello there.")
            reading.changes(**{"now": "done", **wrong})
            await _look(kept)
        assert (await _kept(kept))[0].status == "open"

    async def test_one_settled_while_the_model_was_asked_stays_so(
        self, kept: Seed, reading: Reading
    ) -> None:
        (row,) = await _kept(kept)
        first = await follow_up_repo.list_open(
            kept.db, organization_id=kept.organization.id, user_id=kept.user.id, limit=5
        )
        await _says(kept, "Hello there.")
        reading.changes(now="done", quote="Hello")
        with pytest.MonkeyPatch.context() as patch:

            async def before(*_args: Any, **_values: Any) -> list[PersonalFollowUp]:
                return first

            patch.setattr(follow_up_repo, "list_open", before)
            await OverviewService(kept.db).settle_follow_up(kept.ctx, row.id, "dismissed")
            await _look(kept)
        assert (await _kept(kept))[0].status == "dismissed"

    async def test_an_old_settled_one_is_forgotten(self, kept: Seed, reading: Reading) -> None:
        await kept.db.execute(
            update(PersonalFollowUp).values(
                status="done", settled_at=datetime.now(UTC) - timedelta(days=31)
            )
        )
        await _says(kept, "Hello there.")
        reading.answer = lambda _shown: FollowUpReading(found=[], changed=[])
        await _look(kept)
        assert await _kept(kept) == []


class TestCheckingIn:
    async def test_it_checks_in_once_in_the_ongoing_chat(
        self, page: Seed, reading: Reading
    ) -> None:
        chat = await _says(page)
        reading.finds(title="Send *Priya* the numbers")
        await _look(page)
        assert await page.said() == [], "its time has not come"
        await _time_comes(page)
        assert await _due(page)

        await _look(page)
        await _look(page)

        (said,) = await page.said()
        assert said == (
            "Checking in on something you said you'd do.\n\n"
            "**Send \\*Priya\\* the numbers**: you said so today. I can draft the email. "
            f"[Where you said it](/chat?id={chat})\n\n"
            "Tell me when it's done, or if I should help."
        )
        (bell,) = await page.db.scalars(select(Notification))
        assert "Priya" not in bell.summary and bell.context_url is not None
        assert bell.context_url.startswith("/overview")
        (item,) = (await OverviewService(page.db).read(page.ctx)).follow_ups
        assert item.remind_at is None, "it stays in the list until it is settled"

    async def test_several_come_as_one_message(
        self, page: Seed, reading: Reading, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_follow_ups, "MAX_RAISED", 2)
        _, ongoing = await OverviewService(page.db).ongoing(page.ctx)
        await _says(page, chat=ongoing)
        due = (datetime.now(UTC) + timedelta(days=4)).date().isoformat()
        reading.answer = lambda _shown: FollowUpReading(
            found=[
                FoundFollowUp(message=1, quote="I'll send", title=title, due=when, offer="")
                for title, when in (("Undated", None), ("Dated", due), ("Third", None))
            ],
            changed=[],
        )
        await _look(page)
        await _time_comes(page)
        await _look(page)
        said = (await page.said())[-1]
        assert said.startswith("Checking in on 3 things you said you'd do.\n\n- **Dated**: due on ")
        assert "1 more are in your list." in said
        assert "Where you said it" not in said, "it was said in this very chat"

    async def test_nothing_is_said_where_others_can_read_it(
        self, page: Seed, reading: Reading
    ) -> None:
        await _says(page)
        reading.finds()
        await _look(page)
        await _time_comes(page)
        _, ongoing = await OverviewService(page.db).ongoing(page.ctx)
        page.db.add(
            ConversationShare(
                id=uuid4(),
                conversation_id=ongoing,
                shared_by=page.user.id,
                share_token=uuid4().hex,
            )
        )
        await page.db.flush()
        assert not await _due(page)
        await _look(page)
        assert await page.said() == []

    async def test_the_sweep_queues_a_look_when_one_is_due(
        self, page: Seed, reading: Reading
    ) -> None:
        service = ProactiveService(page.db)
        assert await service.sweep_overviews(now=datetime.now(UTC)) == 0
        await _says(page)
        assert await service.sweep_overviews(now=datetime.now(UTC)) == 1


class TestThePerson:
    @pytest.fixture
    async def row(self, page: Seed, reading: Reading) -> PersonalFollowUp:
        await _says(page)
        reading.finds()
        await _look(page)
        (row,) = await _kept(page)
        return row

    async def test_settles_one_and_takes_it_back(self, page: Seed, row: PersonalFollowUp) -> None:
        service = OverviewService(page.db)
        await service.settle_follow_up(page.ctx, row.id, "done")
        assert (await service.read(page.ctx)).follow_ups == []
        await service.settle_follow_up(page.ctx, row.id, "open")
        (item,) = (await service.read(page.ctx)).follow_ups
        assert item.id == row.id
        assert (await _kept(page))[0].settled_at is None

    async def test_snoozes_one(self, page: Seed, row: PersonalFollowUp) -> None:
        await OverviewService(page.db).snooze_follow_up(page.ctx, row.id, "later")
        remind_at = (await _kept(page))[0].remind_at
        assert remind_at is not None
        assert timedelta(hours=2) < remind_at - datetime.now(UTC) <= timedelta(hours=3)

    async def test_nobody_elses_is_found(self, page: Seed, row: PersonalFollowUp) -> None:
        service = OverviewService(page.db)
        for ctx, follow_up_id in (
            (page.ctx, uuid4()),
            (
                AuthContext(user_id=uuid4(), organization_id=page.organization.id, role="owner"),
                row.id,
            ),
            (AuthContext(user_id=page.user.id, organization_id=uuid4(), role="owner"), row.id),
        ):
            with pytest.raises(NotFoundError):
                await service.settle_follow_up(ctx, follow_up_id, "done")
            with pytest.raises(NotFoundError):
                await service.snooze_follow_up(ctx, follow_up_id, "later")

    async def test_finds_them_in_the_export(self, page: Seed, row: PersonalFollowUp) -> None:
        export = await PersonalDataService(page.db).export(page.user.id, actor_user_id=page.user.id)
        (exported,) = export.follow_ups
        assert exported["quote"] == row.quote

    async def test_deleting_the_chat_takes_it_along(
        self, page: Seed, row: PersonalFollowUp
    ) -> None:
        await page.db.execute(delete(Conversation).where(Conversation.id == row.conversation_id))
        assert await page.db.scalar(select(func.count()).select_from(PersonalFollowUp)) == 0
        # And one deleted while it was being read is skipped rather than failing the look.
        await follow_up_repo.mark_read(
            page.db,
            {row.conversation_id: 1},
            organization_id=page.organization.id,
            user_id=page.user.id,
        )
