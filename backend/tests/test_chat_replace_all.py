"""Whole-CV change card, `op: replace_all` (backlog #34). Fake Groq, no tokens.

The model proposes the whole new CV in one call; the user sees one card and
accepts or rejects it. Accept replaces the CV text only if the CV is still the
one the model saw; other pending cards on that CV then go stale.
"""

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat_change_card import ChatChangeCard
from app.services.chat_card_service import card_history_line
from app.services.chat_service import (
    FOLLOW_UP_NUDGE,
    parse_retry_nudge,
    retry_nudge,
)
from app.services.chat_tools import (
    MALFORMED_CALL_NOTE,
    PROPOSE_CV_EDIT_TOOL,
    WHOLE_CV_SHAPE_NOTE,
    CallRejection,
    check_propose_cv_edit,
)
from app.services.groq_client import build_system_prompt
from tests.test_chat_cards import (
    APPS,
    CV_TEXT,
    _call_chunks,
    _chunk,
    _create_app,
    _create_cv,
    _cv_content,
    _decide,
    _h,
    _propose,
    _send,
)
from tests.test_chat_follows_requests import _send_seq, _SequenceGroq

NEW_CV = (
    "# Jane Doe\n"
    "jane@example.com\n"
    "\n"
    "## Summary\n"
    "SRE, 5 years of production ops.\n"
    "\n"
    "## Skills\n"
    "- Python\n"
    "- Kubernetes"
)
_WHOLE = {"op": "replace_all", "after": NEW_CV}


@pytest.fixture
async def setup(client: httpx.AsyncClient, registered_user: dict) -> dict[str, str]:
    token = registered_user["access_token"]
    cv_id = await _create_cv(client, token, CV_TEXT)
    app_id = await _create_app(client, token, cv_id)
    return {"token": token, "cv_id": cv_id, "app_id": app_id}


def _cards(events: list[tuple[str, Any]]) -> list[dict]:
    return next(data for name, data in events if name == "cards")


def _tokens(events: list[tuple[str, Any]]) -> str:
    return "".join(data["text"] for name, data in events if name == "token")


# ---------------------------------------------------------------------------
# Tool-call validation
# ---------------------------------------------------------------------------


def test_replace_all_parses_with_the_whole_new_cv() -> None:
    edit = check_propose_cv_edit("propose_cv_edit", json.dumps(_WHOLE))

    assert not isinstance(edit, CallRejection)
    assert edit.op == "replace_all"
    assert edit.after_text == NEW_CV
    assert edit.before_text == ""
    assert edit.position is None and edit.anchor_text is None


@pytest.mark.parametrize("op", ["replace_all", "Replace-All", "replace all"])
def test_replace_all_op_spellings(op: str) -> None:
    edit = check_propose_cv_edit(
        "propose_cv_edit", json.dumps({"op": op, "after": NEW_CV})
    )
    assert not isinstance(edit, CallRejection)
    assert edit.op == "replace_all"


@pytest.mark.parametrize(
    "args",
    [
        {"op": "replace_all"},
        {"op": "replace_all", "after": "   "},
        # Not in the CV Markdown shape: no heading at all.
        {"op": "replace_all", "after": "Jane Doe\nSRE with 5 years."},
    ],
)
def test_replace_all_without_a_markdown_cv_is_rejected(args: dict) -> None:
    result = check_propose_cv_edit("propose_cv_edit", json.dumps(args))
    assert isinstance(result, CallRejection)
    assert result.reason == "invalid_args"


def test_truncated_replace_all_is_rejected_not_cut() -> None:
    raw = json.dumps(_WHOLE)
    result = check_propose_cv_edit("propose_cv_edit", raw[: len(raw) // 2])
    assert isinstance(result, CallRejection)
    assert result.reason == "bad_json"


def test_tool_schema_and_nudges_name_replace_all() -> None:
    op_help = PROPOSE_CV_EDIT_TOOL["function"]["parameters"]["properties"]["op"]
    assert "replace_all" in op_help["description"]
    assert "replace_all" in retry_nudge("x")
    assert "replace_all" in parse_retry_nudge([])
    # The no-edit follow-up must not push a whole-CV request into patches.
    assert "replace_all" in FOLLOW_UP_NUDGE


def test_tool_description_follows_the_scope_rule() -> None:
    """The tool description goes out with every request: it must not tell
    the model to split a whole-CV request ("tailor it") into patches."""
    description = PROPOSE_CV_EDIT_TOOL["function"]["description"]
    assert "Propose ONE edit" not in description
    assert "call it several times" not in description
    assert "replace_all" in description
    assert "one call per place" in description


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------


class _App:
    company_name = "Acme"
    role_title = "SRE"
    job_url = None
    status = "researching"
    notes = None


class _Cv:
    content = CV_TEXT


def test_prompt_steers_whole_draft_requests_to_replace_all() -> None:
    prompt = build_system_prompt(_App(), _Cv())  # type: ignore[arg-type]

    assert 'op "replace_all"' in prompt
    assert "whole draft" in prompt
    assert "fitting N pages" in prompt
    # Written in the CV Markdown shape even when the CV is plain text.
    assert "even if the CV block is plain text" in prompt
    # Still never the edited CV as reply text.
    assert "Never write the edited CV out in your reply" in prompt


def test_prompt_picks_replace_all_by_scope_not_by_wording() -> None:
    """Live 2026-11-27: "tailor the CV to the job" got one PROFILE patch.
    Rule 1 has the model judge how much of the CV changes; the examples
    illustrate that test, they are not a list of trigger phrases."""
    prompt = build_system_prompt(_App(), _Cv())  # type: ignore[arg-type]
    rule_1 = prompt.split("\n1. ", 1)[1].split("\n2. ", 1)[0]

    assert "judge how much of the CV" in rule_1
    assert 'op "replace_all"' in rule_1
    assert "tailoring the CV to a job" in rule_1
    assert "translating" in rule_1
    assert "spanning several sections" in rule_1
    assert "one replace, insert or remove call per place" in rule_1
    assert "not a full list" in rule_1
    assert "when unsure, use replace_all" in rule_1
    # The old patch-first push and the separate replace_all rule are gone.
    assert "several calls in one reply are normal" not in prompt
    assert "10. To apply a whole draft" not in prompt


def test_reply_text_rule_covers_replace_all() -> None:
    prompt = build_system_prompt(_App(), _Cv())  # type: ignore[arg-type]
    assert "(replace_all: one line per changed section;" in prompt


# ---------------------------------------------------------------------------
# Chat turn
# ---------------------------------------------------------------------------


async def test_replace_all_becomes_one_card_holding_both_versions(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    events, _ = await _send(
        client,
        setup,
        _chunk("Moved the whole draft."),
        *_call_chunks(0, _WHOLE),
        text="переносим целиком",
    )

    (card,) = _cards(events)
    assert card["op"] == "replace_all"
    assert card["before_text"] == CV_TEXT  # the CV the model saw
    assert card["after_text"] == NEW_CV
    assert card["warning"] is None
    assert card["state"] == "pending"


async def test_replace_all_drops_other_edits_of_the_same_reply(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    events, _ = await _send(
        client,
        setup,
        _chunk("Done."),
        *_call_chunks(0, {"op": "remove", "before": "- jQuery"}),
        *_call_chunks(1, _WHOLE),
    )

    assert [c["op"] for c in _cards(events)] == ["replace_all"]
    assert MALFORMED_CALL_NOTE in _tokens(events)


async def test_truncated_replace_all_makes_no_card(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    raw = json.dumps(_WHOLE)
    cut = [_chunk("Here it is."), *_call_chunks(0, raw[: len(raw) // 2])]
    fake = _SequenceGroq(cut, cut)

    events = await _send_seq(client, setup, fake, "apply the whole draft")

    assert len(fake.calls) == 2  # one parse retry, never more
    assert _cards(events) == []
    assert MALFORMED_CALL_NOTE in _tokens(events)
    assert (await _cv_content(client, setup))["content"] == CV_TEXT


async def test_replace_all_with_unsupported_names_is_left_out(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    invented = NEW_CV + "\n- TanStack Query"
    events, _ = await _send(
        client,
        setup,
        _chunk("Moved it."),
        *_call_chunks(0, {"op": "replace_all", "after": invented}),
    )

    assert _cards(events) == []
    assert "TanStack" in _tokens(events)


async def test_replace_all_dropping_a_section_gets_a_warning(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    no_skills = "# Jane Doe\njane@example.com\n\n## Summary\nSRE."
    broken = [
        _chunk("Shorter."),
        *_call_chunks(0, {"op": "replace_all", "after": no_skills}),
    ]
    fake = _SequenceGroq(broken, broken)

    events = await _send_seq(client, setup, fake, "fit it into 2 pages")

    assert len(fake.calls) == 2  # one structure repair
    (card,) = _cards(events)
    assert card["op"] == "replace_all"
    assert card["warning"] == "This change removes the Skills section."


async def test_plain_text_cv_gaining_markdown_breaks_nothing(
    client: httpx.AsyncClient, registered_user: dict
) -> None:
    token = registered_user["access_token"]
    plain = (
        "Jane Doe\njane@example.com\nSummary\nSRE, 5 years of production ops.\n"
        "Skills: Python, Kubernetes"
    )
    cv_id = await _create_cv(client, token, plain)
    app_id = await _create_app(client, token, cv_id)
    s = {"token": token, "cv_id": cv_id, "app_id": app_id}

    events, fake = await _send(
        client, s, _chunk("Moved."), *_call_chunks(0, _WHOLE), text="переносим"
    )

    assert len(fake.calls) == 1
    (card,) = _cards(events)
    assert card["warning"] is None


# ---------------------------------------------------------------------------
# Accept / reject
# ---------------------------------------------------------------------------


async def test_accept_replaces_the_whole_cv(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    (card,) = await _propose(client, setup, _WHOLE)
    version = (await _cv_content(client, setup))["version"]

    resp = await _decide(client, setup, card["id"])

    assert resp.status_code == 200
    assert resp.json()["state"] == "accepted"
    cv = await _cv_content(client, setup)
    assert cv["content"] == NEW_CV
    assert cv["version"] == version + 1


async def test_accept_after_the_cv_changed_is_stale(
    client: httpx.AsyncClient, setup: dict[str, str], db_session: AsyncSession
) -> None:
    (card,) = await _propose(client, setup, _WHOLE)
    cv = await _cv_content(client, setup)
    edited = await client.patch(
        f"/api/v1/cvs/{setup['cv_id']}",
        json={"content": CV_TEXT + "\n- Go", "version": cv["version"]},
        headers=_h(setup["token"]),
    )
    assert edited.status_code == 200, edited.text

    resp = await _decide(client, setup, card["id"])

    assert resp.status_code == 409
    assert resp.json()["detail"] == "CARD_STALE"
    assert (await _cv_content(client, setup))["content"] == CV_TEXT + "\n- Go"


async def test_accept_on_a_crlf_cv_still_applies(
    client: httpx.AsyncClient, registered_user: dict
) -> None:
    token = registered_user["access_token"]
    cv_id = await _create_cv(client, token, CV_TEXT.replace("\n", "\r\n"))
    app_id = await _create_app(client, token, cv_id)
    s = {"token": token, "cv_id": cv_id, "app_id": app_id}
    (card,) = await _propose(client, s, _WHOLE)

    resp = await _decide(client, s, card["id"])

    assert resp.status_code == 200
    assert (await _cv_content(client, s))["content"] == NEW_CV


async def test_accepting_replace_all_makes_other_pending_cards_stale(
    client: httpx.AsyncClient, setup: dict[str, str], db_session: AsyncSession
) -> None:
    (card,) = await _propose(client, setup, _WHOLE)
    # A pending card on the same CV, from the same reply (stored by hand: the
    # chat never pairs replace_all with other edits).
    other = ChatChangeCard(
        application_id=setup["app_id"],
        message_id=card["message_id"],
        cv_id=setup["cv_id"],
        op="remove",
        before_text="- Python",
        after_text="",
        state="pending",
    )
    db_session.add(other)
    await db_session.commit()
    other_id = other.id

    assert (await _decide(client, setup, card["id"])).status_code == 200

    db_session.expire_all()
    state = await db_session.scalar(
        select(ChatChangeCard.state).where(ChatChangeCard.id == other_id)
    )
    assert state == "stale"


async def test_a_pending_replace_all_goes_stale_after_another_card_is_accepted(
    client: httpx.AsyncClient, setup: dict[str, str], db_session: AsyncSession
) -> None:
    (whole,) = await _propose(client, setup, _WHOLE)
    other = ChatChangeCard(
        application_id=setup["app_id"],
        message_id=whole["message_id"],
        cv_id=setup["cv_id"],
        op="remove",
        before_text="- jQuery",
        after_text="",
        state="pending",
    )
    db_session.add(other)
    await db_session.commit()

    assert (await _decide(client, setup, other.id)).status_code == 200
    resp = await _decide(client, setup, whole["id"])

    assert resp.status_code == 409
    assert resp.json()["detail"] == "CARD_STALE"


async def test_reject_leaves_the_cv_alone(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    (card,) = await _propose(client, setup, _WHOLE)

    resp = await _decide(client, setup, card["id"], "reject")

    assert resp.status_code == 200
    assert (await _cv_content(client, setup))["content"] == CV_TEXT


# ---------------------------------------------------------------------------
# History note
# ---------------------------------------------------------------------------


def test_history_line_does_not_quote_the_whole_cv() -> None:
    card = ChatChangeCard(
        op="replace_all",
        before_text=CV_TEXT,
        after_text=NEW_CV,
        state="accepted",
    )
    line = card_history_line(card, quote_removed=True)

    assert line.startswith("- accepted: replace_all")
    assert "Earlier text" not in line
    assert "jQuery" not in line


async def test_history_after_accept_tells_the_model(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    (card,) = await _propose(client, setup, _WHOLE)
    await _decide(client, setup, card["id"])

    _, fake = await _send(client, setup, _chunk("ok"), text="thanks")

    notes = [
        m["content"]
        for m in fake.calls[0]["messages"]
        if m["role"] == "system" and "CARD EDITS" in m["content"]
    ]
    assert any("accepted: replace_all" in n for n in notes)


async def test_history_endpoint_returns_the_card(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    await _propose(client, setup, _WHOLE)
    resp = await client.get(
        f"{APPS}/{setup['app_id']}/chat", headers=_h(setup["token"])
    )
    assert [c["op"] for c in resp.json()[-1]["cards"]] == ["replace_all"]


# ---------------------------------------------------------------------------
# Shape check relative to the CV the card is made against
# ---------------------------------------------------------------------------

PLAIN_CV = (
    "JANE DOE\n"
    "jane@example.com\n"
    "\n"
    "PROFILE\n"
    "SRE, 5 years of production ops.\n"
    "\n"
    "SKILLS\n"
    "Python, Kubernetes"
)
PLAIN_AFTER = (
    "JANE DOE\n"
    "jane@example.com\n"
    "\n"
    "PROFILE\n"
    "SRE with 5 years of production ops and Kubernetes.\n"
    "\n"
    "SKILLS\n"
    "Kubernetes, Python"
)
_PLAIN_WHOLE = {"op": "replace_all", "after": PLAIN_AFTER}


def test_plain_cv_may_be_replaced_by_plain_text() -> None:
    """Live 2026-11-30: a 15k plain-text CV; the model kept the plain shape
    and both replace_all calls were rejected for having no heading."""
    edit = check_propose_cv_edit(
        "propose_cv_edit", json.dumps(_PLAIN_WHOLE), cv=PLAIN_CV
    )
    assert not isinstance(edit, CallRejection)
    assert edit.after_text == PLAIN_AFTER


def test_cv_with_only_entry_headings_counts_as_plain() -> None:
    cv = "JANE DOE\n\n### SRE — Acme\nOps."
    edit = check_propose_cv_edit("propose_cv_edit", json.dumps(_PLAIN_WHOLE), cv=cv)
    assert not isinstance(edit, CallRejection)


@pytest.mark.parametrize("cv", [CV_TEXT, "Jane\n\n  ## Skills\nPython", None])
def test_markdown_cv_still_needs_a_heading(cv: str | None) -> None:
    result = check_propose_cv_edit("propose_cv_edit", json.dumps(_PLAIN_WHOLE), cv=cv)
    assert isinstance(result, CallRejection)
    assert [e["type"] for e in result.log_fields["errors"]] == ["replace_all_shape"]


@pytest.mark.parametrize("after", [None, "", "  \n\t "])
def test_plain_cv_still_rejects_an_empty_whole_cv(after: str | None) -> None:
    args = json.dumps({"op": "replace_all", "after": after})
    result = check_propose_cv_edit("propose_cv_edit", args, cv=PLAIN_CV)
    assert isinstance(result, CallRejection)
    assert result.reason == "invalid_args"


async def _plain_setup(client: httpx.AsyncClient, token: str) -> dict[str, str]:
    cv_id = await _create_cv(client, token, PLAIN_CV)
    app_id = await _create_app(client, token, cv_id)
    return {"token": token, "cv_id": cv_id, "app_id": app_id}


async def test_plain_cv_gets_a_plain_whole_cv_card(
    client: httpx.AsyncClient, registered_user: dict
) -> None:
    s = await _plain_setup(client, registered_user["access_token"])

    events, fake = await _send(
        client,
        s,
        _chunk("Tailored it."),
        *_call_chunks(0, _PLAIN_WHOLE),
        text="Адаптируй CV полностью под вакансию",
    )

    assert len(fake.calls) == 1  # no parse retry, no structure repair
    (card,) = _cards(events)
    assert card["op"] == "replace_all"
    assert card["before_text"] == PLAIN_CV
    assert card["after_text"] == PLAIN_AFTER
    assert card["warning"] is None
    assert MALFORMED_CALL_NOTE not in _tokens(events)


# ---------------------------------------------------------------------------
# Retry nudge after a shape rejection
# ---------------------------------------------------------------------------

_SHAPE_FIX = 'a "# Name" line'


def test_shape_rejection_nudge_says_what_to_fix() -> None:
    rejection = check_propose_cv_edit(
        "propose_cv_edit", json.dumps(_PLAIN_WHOLE), cv=CV_TEXT
    )
    assert isinstance(rejection, CallRejection)

    nudge = parse_retry_nudge([rejection])

    assert _SHAPE_FIX in nudge
    assert '"## Section" headings' in nudge
    assert "code fence" in nudge
    # Never the model's text.
    assert "PROFILE" not in nudge


def test_other_rejections_get_no_shape_line() -> None:
    bad = check_propose_cv_edit("propose_cv_edit", json.dumps({"op": "replace"}))
    assert isinstance(bad, CallRejection)
    assert _SHAPE_FIX not in parse_retry_nudge([bad])
    assert _SHAPE_FIX not in parse_retry_nudge([])


async def test_chat_retry_after_a_shape_rejection_carries_the_shape_line(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    plain = [_chunk("Tailored."), *_call_chunks(0, _PLAIN_WHOLE)]
    fake = _SequenceGroq(plain, [_chunk("Tailored."), *_call_chunks(0, _WHOLE)])

    events = await _send_seq(client, setup, fake, "tailor the whole CV")

    assert len(fake.calls) == 2
    nudge = fake.calls[1]["messages"][-1]
    assert nudge["role"] == "system"
    assert _SHAPE_FIX in nudge["content"]
    (card,) = _cards(events)
    assert card["after_text"] == NEW_CV


# ---------------------------------------------------------------------------
# Still the wrong shape after the retry: a specific note
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "language"),
    [("tailor the whole CV", "en"), ("Адаптируй CV полностью под вакансию", "ru")],
)
async def test_whole_cv_in_the_wrong_shape_twice_gets_the_shape_note(
    client: httpx.AsyncClient, setup: dict[str, str], text: str, language: str
) -> None:
    plain = [_chunk("Tailored."), *_call_chunks(0, _PLAIN_WHOLE)]
    fake = _SequenceGroq(plain, plain)

    events = await _send_seq(client, setup, fake, text)

    assert len(fake.calls) == 2  # one parse retry, never more
    assert _cards(events) == []
    tokens = _tokens(events)
    assert WHOLE_CV_SHAPE_NOTE[language] in tokens  # type: ignore[index]
    assert MALFORMED_CALL_NOTE not in tokens
    assert (await _cv_content(client, setup))["content"] == CV_TEXT


def test_shape_note_points_to_structure_my_cv() -> None:
    assert WHOLE_CV_SHAPE_NOTE["en"] == (
        "The assistant returned the whole CV in a format the app can't use. "
        "Try again, or use “Structure my CV” first."
    )
    assert "Structure my CV" in WHOLE_CV_SHAPE_NOTE["ru"]


# ---------------------------------------------------------------------------
# One wrapping code fence around the whole CV is stripped
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "after",
    [
        f"```markdown\n{NEW_CV}\n```",
        f"```\n{NEW_CV}\n```",
        f"```md\n{NEW_CV}\n```",
        f"\n  ```Markdown  \n{NEW_CV}\n```  \n",
        f"```markdown\r\n{NEW_CV}\r\n```",
    ],
)
def test_one_wrapping_fence_is_stripped(after: str) -> None:
    args = json.dumps({"op": "replace_all", "after": after})
    edit = check_propose_cv_edit("propose_cv_edit", args, cv=CV_TEXT)
    assert not isinstance(edit, CallRejection)
    assert edit.after_text == NEW_CV


def test_a_cv_with_inner_fences_is_left_as_is() -> None:
    after = "```\nA\n```\n\nJANE DOE\n\n```\nB\n```"
    args = json.dumps({"op": "replace_all", "after": after})
    edit = check_propose_cv_edit("propose_cv_edit", args, cv=PLAIN_CV)
    assert not isinstance(edit, CallRejection)
    assert edit.after_text == after


@pytest.mark.parametrize("after", ["```\n```", "```markdown\n  \n```"])
def test_an_empty_fenced_cv_is_rejected(after: str) -> None:
    args = json.dumps({"op": "replace_all", "after": after})
    result = check_propose_cv_edit("propose_cv_edit", args, cv=PLAIN_CV)
    assert isinstance(result, CallRejection)


def test_a_fenced_plain_cv_still_needs_headings_on_a_markdown_cv() -> None:
    args = json.dumps({"op": "replace_all", "after": f"```\n{PLAIN_AFTER}\n```"})
    result = check_propose_cv_edit("propose_cv_edit", args, cv=CV_TEXT)
    assert isinstance(result, CallRejection)
    assert result.is_replace_all_shape


def test_only_replace_all_is_unfenced() -> None:
    fenced = "```\nPython\n```"
    args = json.dumps({"op": "replace", "before": "- Python", "after": fenced})
    edit = check_propose_cv_edit("propose_cv_edit", args, cv=CV_TEXT)
    assert not isinstance(edit, CallRejection)
    assert edit.after_text == fenced


async def test_fenced_whole_cv_card_holds_no_fence_lines(
    client: httpx.AsyncClient, setup: dict[str, str]
) -> None:
    fenced = {"op": "replace_all", "after": f"```markdown\n{NEW_CV}\n```"}
    events, _ = await _send(client, setup, _chunk("Done."), *_call_chunks(0, fenced))

    (card,) = _cards(events)
    assert card["after_text"] == NEW_CV
    (accepted,) = [card]
    assert (await _decide(client, setup, accepted["id"])).status_code == 200
    assert "```" not in (await _cv_content(client, setup))["content"]


@pytest.mark.parametrize("tag", ["text", "plaintext", "txt", "TEXT"])
def test_a_plain_cv_in_a_text_fence_is_unfenced(tag: str) -> None:
    """A plain CV is likelier to come back in a ```text fence than in a
    ```markdown one; its fence lines must not land in the CV either."""
    after = f"```{tag}\n{PLAIN_AFTER}\n```"
    args = json.dumps({"op": "replace_all", "after": after})
    edit = check_propose_cv_edit("propose_cv_edit", args, cv=PLAIN_CV)
    assert not isinstance(edit, CallRejection)
    assert edit.after_text == PLAIN_AFTER


def test_a_fence_opener_with_more_than_a_tag_is_not_unfenced() -> None:
    after = f"```python print(1)\n{PLAIN_AFTER}\n```"
    args = json.dumps({"op": "replace_all", "after": after})
    edit = check_propose_cv_edit("propose_cv_edit", args, cv=PLAIN_CV)
    assert not isinstance(edit, CallRejection)
    assert edit.after_text == after
