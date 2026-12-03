"""Whole-CV cards in a chat turn: empty reply text, markers added to wrapped
lines, the 2-page budget. Fake Groq, no tokens; synthetic CVs only."""

from typing import Any

import httpx
import pytest

from app.services.whole_cv_check import WHOLE_CV_MAX_CHARS
from tests.test_chat_cards import (
    APPS,
    _call_chunks,
    _chunk,
    _create_app,
    _create_cv,
    _h,
)
from tests.test_chat_follows_requests import _send_seq, _SequenceGroq

WRAPPED_LINE = "a worker's profile, history and shifts by day with approve actions."
# A Markdown CV with a hard-wrapped paragraph: WRAPPED_LINE continues the
# line above it.
CV = (
    "# Alex Sample\n"
    "Frontend Engineer\n"
    "\n"
    "## Summary\n"
    "Engineer with five years of React.\n"
    "\n"
    "## Experience\n"
    "### Engineer — Example Co\n"
    "2020 – 2024\n"
    "Built the schedule screen and the shift calendar, where a manager opens\n"
    f"{WRAPPED_LINE}\n"
    "\n"
    "## Skills\n"
    "- React\n"
    "- TypeScript"
)
TAILORED = CV.replace(
    "Engineer with five years of React.",
    "Frontend engineer with five years of React and TypeScript.",
)
MARKED = TAILORED.replace(WRAPPED_LINE, "* " + WRAPPED_LINE)
# Over the budget with nothing invented: the Summary line repeated.
LONG = TAILORED.replace(
    "## Experience",
    "Engineer with five years of React.\n" * (WHOLE_CV_MAX_CHARS // 30)
    + "\n## Experience",
)


@pytest.fixture
async def setup(client: httpx.AsyncClient, registered_user: dict) -> dict[str, str]:
    token = registered_user["access_token"]
    cv_id = await _create_cv(client, token, CV)
    app_id = await _create_app(client, token, cv_id)
    return {"token": token, "cv_id": cv_id, "app_id": app_id}


def _whole(after: str, text: str = "") -> list[Any]:
    chunks = [_chunk(text)] if text else []
    return [*chunks, *_call_chunks(0, {"op": "replace_all", "after": after})]


def _cards(events: list[tuple[str, Any]]) -> list[dict]:
    return next(data for name, data in events if name == "cards")


def _reply(events: list[tuple[str, Any]]) -> str | None:
    return next((data["text"] for name, data in events if name == "reply"), None)


def _tokens(events: list[tuple[str, Any]]) -> str:
    return "".join(data["text"] for name, data in events if name == "token")


async def _saved_reply(client: httpx.AsyncClient, s: dict[str, str]) -> str:
    resp = await client.get(f"{APPS}/{s['app_id']}/chat", headers=_h(s["token"]))
    return resp.json()[-1]["content"]


# ---------------------------------------------------------------------------
# Empty reply text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "summary"),
    [
        (
            "rewrite the whole CV with the changes",
            (
                "Proposed a new version of the whole CV (see the card below). "
                "Changed: Summary."
            ),
        ),
        (
            "перепиши всё CV",
            "Предложил новую версию всего CV (см. карточку ниже). Изменено: Summary.",
        ),
    ],
)
async def test_a_whole_cv_card_without_text_gets_a_summary(
    client: httpx.AsyncClient, setup: dict[str, str], text: str, summary: str
) -> None:
    fake = _SequenceGroq(_whole(TAILORED))

    events = await _send_seq(client, setup, fake, text)

    assert len(fake.calls) == 1
    assert _reply(events) == summary
    assert _cards(events)[0]["after_text"] == TAILORED
    assert await _saved_reply(client, setup) == summary


async def test_a_whitespace_reply_is_replaced_by_the_summary(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(TAILORED, text="\n "))

    events = await _send_seq(client, setup, fake, "tailor it")

    assert _reply(events) is not None
    assert _reply(events).startswith("Proposed a new version")  # type: ignore[union-attr]


async def test_the_models_own_text_is_kept(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(TAILORED, text="Summary: leads with TypeScript."))

    events = await _send_seq(client, setup, fake, "tailor it")

    assert _reply(events) is None
    assert _tokens(events) == "Summary: leads with TypeScript."


async def test_a_patch_card_without_text_gets_no_summary(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    edit = {"op": "replace", "before": "- React", "after": "- React 18"}
    fake = _SequenceGroq(_call_chunks(0, edit))

    events = await _send_seq(client, setup, fake, "say React 18")

    assert _reply(events) is None
    assert await _saved_reply(client, setup) == ""


# ---------------------------------------------------------------------------
# Markers added to wrapped lines
# ---------------------------------------------------------------------------


async def test_markers_on_wrapped_lines_get_one_retry(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(MARKED, "Tailored."), _whole(TAILORED, "Tailored."))

    events = await _send_seq(client, setup, fake, "tailor it")

    assert len(fake.calls) == 2
    nudge = fake.calls[1]["messages"][-1]
    assert nudge["role"] == "system"
    assert "markers" in nudge["content"] and "1 line(s)" in nudge["content"]
    assert WRAPPED_LINE not in nudge["content"]  # never echoes CV text
    (card,) = _cards(events)
    assert card["after_text"] == TAILORED
    assert card["warning"] is None


async def test_markers_still_there_after_the_retry_are_stripped(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(MARKED, "Tailored."), _whole(MARKED, "Tailored."))

    events = await _send_seq(client, setup, fake, "tailor it")

    assert len(fake.calls) == 2  # one retry, never more
    (card,) = _cards(events)
    assert card["after_text"] == TAILORED


async def test_a_retry_with_no_whole_cv_keeps_the_first_card_repaired(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(MARKED, "Tailored."), [_chunk("Sorry.")])

    events = await _send_seq(client, setup, fake, "tailor it")

    assert len(fake.calls) == 2
    (card,) = _cards(events)
    assert card["after_text"] == TAILORED


async def test_a_clean_whole_cv_within_budget_gets_no_retry(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(TAILORED, "Tailored."))

    events = await _send_seq(client, setup, fake, "tailor it")

    assert len(fake.calls) == 1
    assert _cards(events)[0]["warning"] is None


# ---------------------------------------------------------------------------
# 2-page budget
# ---------------------------------------------------------------------------


async def test_an_over_budget_whole_cv_gets_one_retry_to_shorten(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(LONG, "Tailored."), _whole(TAILORED, "Shortened."))

    events = await _send_seq(client, setup, fake, "tailor it")

    assert len(fake.calls) == 2
    nudge = fake.calls[1]["messages"][-1]["content"]
    assert f"It is {len(LONG)} characters" in nudge
    assert f"at most {WHOLE_CV_MAX_CHARS}" in nudge
    (card,) = _cards(events)
    assert card["after_text"] == TAILORED
    assert card["warning"] is None


@pytest.mark.parametrize(
    ("text", "word"), [("tailor it", "characters"), ("адаптируй", "символов")]
)
async def test_still_over_budget_keeps_the_card_with_a_warning(
    client: httpx.AsyncClient, setup: dict[str, str], text: str, word: str
) -> None:
    fake = _SequenceGroq(_whole(LONG, "Tailored."), _whole(LONG, "Tailored."))

    events = await _send_seq(client, setup, fake, text)

    assert len(fake.calls) == 2  # one retry, never more
    (card,) = _cards(events)
    assert card["after_text"] == LONG
    assert str(len(LONG)) in card["warning"] and word in card["warning"]


async def test_the_length_warning_follows_a_structure_warning(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    no_skills = LONG.replace("\n\n## Skills\n- React\n- TypeScript", "")
    fake = _SequenceGroq(_whole(no_skills, "Tailored."))

    events = await _send_seq(client, setup, fake, "tailor it")

    (card,) = _cards(events)
    assert card["warning"].startswith("This change removes the Skills section.")
    assert "characters" in card["warning"]
