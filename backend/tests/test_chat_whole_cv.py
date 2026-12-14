"""Whole-CV cards in a chat turn: empty reply text, markers added to wrapped
lines, the 2-page budget. Fake Groq, no tokens; synthetic CVs only."""

from collections.abc import AsyncIterator
from typing import Any

import groq
import httpx
import pytest

from app.services.chat_tools import WHOLE_CV_RETRY_KEPT_NOTE
from app.services.groq_client import build_system_prompt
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
    assert _tokens(events).endswith(WHOLE_CV_RETRY_KEPT_NOTE["en"])
    assert await _saved_reply(client, setup) == (
        f"Tailored.\n\nSorry.\n\n{WHOLE_CV_RETRY_KEPT_NOTE['en']}"
    )


class _RetryRateLimitedGroq(_SequenceGroq):
    """The first request is scripted; the retry gets Groq's 429."""

    async def _create(self, **kwargs: Any) -> AsyncIterator[Any]:
        if self.calls:
            self.calls.append(kwargs)
            request = httpx.Request("POST", "http://groq.test")
            raise groq.RateLimitError(
                "Rate limit reached",
                response=httpx.Response(429, request=request),
                body={"error": {"message": "Rate limit reached"}},
            )
        return await super()._create(**kwargs)


@pytest.mark.parametrize(
    ("text", "language"), [("tailor it", "en"), ("адаптируй", "ru")]
)
async def test_a_rate_limited_retry_keeps_the_first_card_with_a_note(
    client: httpx.AsyncClient, setup: dict[str, str], text: str, language: str
) -> None:
    fake = _RetryRateLimitedGroq(_whole(LONG, "Tailored."))

    events = await _send_seq(client, setup, fake, text)

    assert len(fake.calls) == 2
    (card,) = _cards(events)
    assert card["after_text"] == LONG
    assert card["warning"]  # still over the budget
    note = WHOLE_CV_RETRY_KEPT_NOTE[language]  # type: ignore[index]
    assert _tokens(events) == f"Tailored.\n\n{note}"
    assert await _saved_reply(client, setup) == f"Tailored.\n\n{note}"


async def test_a_retry_left_out_by_the_fact_guard_keeps_its_note(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    invented = TAILORED + "\n- TanStack Query"
    fake = _SequenceGroq(_whole(LONG, "Tailored."), _whole(invented, "Shortened."))

    events = await _send_seq(client, setup, fake, "tailor it")

    (card,) = _cards(events)
    assert card["after_text"] == LONG
    tokens = _tokens(events)
    assert "it adds TanStack" in tokens  # the fact guard's note
    assert tokens.endswith(WHOLE_CV_RETRY_KEPT_NOTE["en"])


async def test_a_usable_retry_gets_no_kept_note(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(LONG, "Tailored."), _whole(TAILORED, "Shortened."))

    events = await _send_seq(client, setup, fake, "tailor it")

    assert WHOLE_CV_RETRY_KEPT_NOTE["en"] not in _tokens(events)


async def test_markers_asked_for_get_no_retry_and_stay(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fake = _SequenceGroq(_whole(MARKED, "Bulleted."))

    events = await _send_seq(client, setup, fake, "turn the experience into bullets")

    assert len(fake.calls) == 1
    assert _cards(events)[0]["after_text"] == MARKED


async def test_a_stray_heading_marker_is_stripped_before_the_structure_check(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    """A "## " added to a wrapped line is no new section: dropping Skills
    reads as a removal, not as a rename to that line."""
    no_skills = TAILORED.replace("\n\n## Skills\n- React\n- TypeScript", "")
    stray = no_skills.replace(WRAPPED_LINE, "## " + WRAPPED_LINE)
    fake = _SequenceGroq(_whole(stray, "Tailored."))

    events = await _send_seq(client, setup, fake, "tailor it")

    (card,) = _cards(events)
    assert card["after_text"] == no_skills
    assert card["warning"] == "This change removes the Skills section."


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


# ---------------------------------------------------------------------------
# Prompt rules
# ---------------------------------------------------------------------------


class _App:
    company_name = "Acme"
    role_title = "Frontend Engineer"
    job_url = None
    status = "applied"
    notes = None


class _Cv:
    content = CV


def _prompt() -> str:
    return build_system_prompt(_App(), _Cv())  # type: ignore[arg-type]


def test_prompt_says_the_whole_cv_fits_two_pages() -> None:
    prompt = _prompt()
    assert (
        f"A whole CV (replace_all) must fit 2 A4 pages: at most "
        f"{WHOLE_CV_MAX_CHARS} characters." in prompt
    )
    assert "shortening older roles, merging similar bullets" in prompt
    assert "dropping repetition; never invent facts" in prompt


def test_prompt_says_how_deep_tailoring_goes() -> None:
    prompt = _prompt()
    assert "Tailoring to a job reshapes the summary and the order and emphasis" in (
        prompt
    )
    assert "with facts already in the CV" in prompt
    assert "not only the points an earlier review named" in prompt
    # The fact guard's rule is still there.
    assert "never add a skill or experience from the job post" in prompt


def test_prompt_answers_is_that_it_in_the_text() -> None:
    prompt = _prompt()
    assert '("is that it?", "more?"), answer in your reply text' in prompt
    assert "Propose more edits only if there are real ones." in prompt


def test_prompt_never_leaves_a_whole_cv_reply_empty() -> None:
    prompt = _prompt()
    assert "(replace_all: one line per changed section; never leave the text" in (
        prompt
    )
    assert "later.A request" not in prompt
