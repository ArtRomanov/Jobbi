"""Whole-CV edit checks (`whole_cv_check`): pure helpers, synthetic CVs."""

import pytest

from app.services.whole_cv_check import (
    MAX_CV_PAGES,
    WHOLE_CV_MAX_CHARS,
    asks_for_list,
    check_whole_cv,
    length_warning,
    spurious_markup_lines,
    strip_spurious_markup,
    whole_cv_retry_nudge,
    whole_cv_summary,
)

# A plain-text CV whose paragraphs are hard-wrapped: the second line of the
# "Built the schedule" paragraph continues the first one.
WRAPPED_CV = (
    "Alex Sample\n"
    "Frontend Engineer\n"
    "\n"
    "Built the schedule screen and the shift calendar, where a manager opens\n"
    "a worker's profile, history and shifts by day with approve actions.\n"
    "Shipped the export.\n"
    "\n"
    "Skills\n"
    "React, TypeScript\n"
    "jQuery"
)


def _with_line(cv: str, old: str, new: str) -> str:
    assert old in cv
    return cv.replace(old, new, 1)


@pytest.mark.parametrize("marker", ["* ", "- ", "• ", "# ", "> ", "  * "])
def test_a_marker_added_to_a_continuation_line_is_spurious(marker: str) -> None:
    line = "a worker's profile, history and shifts by day with approve actions."
    after = _with_line(WRAPPED_CV, line, marker + line)

    assert spurious_markup_lines(WRAPPED_CV, after) == [4]
    assert strip_spurious_markup(WRAPPED_CV, after) == WRAPPED_CV


def test_the_live_shape_is_caught_next_to_other_changes() -> None:
    """The live card also changed other lines: only the marker is undone."""
    line = "a worker's profile, history and shifts by day with approve actions."
    after = _with_line(WRAPPED_CV, line, "* " + line)
    after = _with_line(after, "Frontend Engineer", "Senior Frontend Engineer")

    fixed = strip_spurious_markup(WRAPPED_CV, after)

    assert fixed == _with_line(
        WRAPPED_CV, "Frontend Engineer", "Senior Frontend Engineer"
    )


def test_a_marker_on_a_line_of_its_own_is_kept() -> None:
    """Structuring a plain CV adds "- " to items on their own lines."""
    after = _with_line(WRAPPED_CV, "Shipped the export.", "- Shipped the export.")
    after = _with_line(after, "React, TypeScript", "- React, TypeScript")
    after = _with_line(after, "jQuery", "- jQuery")

    assert spurious_markup_lines(WRAPPED_CV, after) == []
    assert strip_spurious_markup(WRAPPED_CV, after) == after


def test_a_reworded_continuation_is_not_touched() -> None:
    line = "a worker's profile, history and shifts by day with approve actions."
    after = _with_line(WRAPPED_CV, line, "* a worker's profile and shifts.")

    assert spurious_markup_lines(WRAPPED_CV, after) == []


def test_a_continuation_after_a_short_line_is_not_assumed() -> None:
    cv = "Skills\nreact, typescript\n"
    assert spurious_markup_lines(cv, "Skills\n- react, typescript\n") == []


def test_a_continuation_after_a_full_sentence_is_not_assumed() -> None:
    cv = (
        "Built the schedule screen and the shift calendar for the managers.\n"
        "shipped the export in March.\n"
    )
    after = cv.replace("shipped", "- shipped")
    assert spurious_markup_lines(cv, after) == []


def test_crlf_cv_keeps_its_line_endings_when_repaired() -> None:
    cv = WRAPPED_CV.replace("\n", "\r\n")
    line = "a worker's profile, history and shifts by day with approve actions."
    after = cv.replace(line, "* " + line)

    assert strip_spurious_markup(cv, after) == cv


def test_crlf_cv_repaired_in_an_lf_reply_gets_no_carriage_return() -> None:
    cv = WRAPPED_CV.replace("\n", "\r\n")
    line = "a worker's profile, history and shifts by day with approve actions."
    after = WRAPPED_CV.replace(line, "* " + line)  # the model answered in LF

    fixed = strip_spurious_markup(cv, after)

    assert "\r" not in fixed
    assert fixed == WRAPPED_CV


@pytest.mark.parametrize(
    "message",
    [
        "Turn my experience into bullet points",
        "convert the summary to a bulleted list",
        "format each role as bullets",
        "rewrite the projects as a list",
        "make it bulleted",
        "put the projects as a list",
        "bullet-point it",
        "itemize the duties",
        "Сделай опыт списком",
        "оформи опыт в виде списка",
        "сделай маркированный список",
        "оформи проекты пунктами",
        "распиши по пунктам",
        "разбей на пункты",
    ],
)
def test_markers_asked_for_by_the_user_are_kept(message: str) -> None:
    line = "a worker's profile, history and shifts by day with approve actions."
    after = _with_line(WRAPPED_CV, line, "- " + line)

    assert asks_for_list(message)
    assert spurious_markup_lines(WRAPPED_CV, after, user_message=message) == []
    assert strip_spurious_markup(WRAPPED_CV, after, user_message=message) == after
    assert check_whole_cv(WRAPPED_CV, after, user_message=message).spurious_lines == 0


@pytest.mark.parametrize(
    "message",
    [
        "tailor my CV",
        "list the changes you made",
        "is that it?",
        "make the bullets stronger",
        "rewrite the bullet points",
        "усили пункты опыта",
        "исправь пунктуацию",
    ],
)
def test_other_requests_do_not_ask_for_a_list(message: str) -> None:
    assert not asks_for_list(message)


def test_cyrillic_continuation_is_caught() -> None:
    cv = (
        "Сделал экран расписания и календарь смен, где менеджер открывает\n"
        "профиль сотрудника, историю и смены по дням.\n"
    )
    after = cv.replace("профиль", "* профиль")
    assert spurious_markup_lines(cv, after) == [1]


# ---------------------------------------------------------------------------
# Length budget
# ---------------------------------------------------------------------------


def test_budget_is_two_pages() -> None:
    assert MAX_CV_PAGES == 2
    assert 8_500 <= WHOLE_CV_MAX_CHARS <= 10_000


def test_check_flags_length_and_markers() -> None:
    fits = check_whole_cv(WRAPPED_CV, WRAPPED_CV)
    assert not fits.needs_retry

    long = check_whole_cv(WRAPPED_CV, "x" * (WHOLE_CV_MAX_CHARS + 1))
    assert long.over_budget and long.needs_retry and long.spurious_lines == 0


def test_retry_nudge_names_only_what_is_wrong() -> None:
    marked = whole_cv_retry_nudge(
        check_whole_cv(WRAPPED_CV, WRAPPED_CV.replace("a worker's", "* a worker's"))
    )
    assert "markers" in marked and "characters" not in marked

    long = whole_cv_retry_nudge(check_whole_cv("", "x" * 10_001))
    assert (
        f"10001 characters; the whole CV must be at most {WHOLE_CV_MAX_CHARS}" in long
    )
    assert "Never invent facts" in long and "markers" not in long
    assert "ONE replace_all" in long


@pytest.mark.parametrize(
    ("language", "word"), [("en", "characters"), ("ru", "символов")]
)
def test_length_warning(language: str, word: str) -> None:
    assert length_warning("x" * WHOLE_CV_MAX_CHARS, language) is None  # type: ignore[arg-type]
    warning = length_warning("x" * (WHOLE_CV_MAX_CHARS + 5), language)  # type: ignore[arg-type]
    assert warning is not None
    assert str(WHOLE_CV_MAX_CHARS + 5) in warning and word in warning


# ---------------------------------------------------------------------------
# Summary for a whole-CV card sent without text
# ---------------------------------------------------------------------------

MD_CV = (
    "# Alex Sample\n"
    "Frontend Engineer\n"
    "\n"
    "## Summary\n"
    "Engineer.\n"
    "\n"
    "## Experience\n"
    "- Built A.\n"
    "\n"
    "## Skills\n"
    "- React\n"
)


def test_summary_lists_changed_added_and_removed_sections() -> None:
    after = MD_CV.replace("Engineer.\n", "Frontend engineer, React.\n").replace(
        "## Skills\n- React\n", "## Languages\n- English\n"
    )

    summary = whole_cv_summary(MD_CV, after, "en")

    assert summary == (
        "Proposed a new version of the whole CV (see the card below). "
        "Changed: Summary. Added: Languages. Removed: Skills."
    )


def test_summary_counts_the_header_and_a_new_order() -> None:
    after = (
        "# Alex Sample\nSenior Frontend Engineer\n\n## Experience\n- Built A.\n\n"
        "## Summary\nEngineer.\n\n## Skills\n- React\n"
    )
    summary = whole_cv_summary(MD_CV, after, "en")
    assert "Changed: Header." in summary and "Sections reordered." in summary


def test_summary_ignores_blank_lines_at_section_edges() -> None:
    after = MD_CV.replace("## Summary\n", "## Summary\n\n")
    assert whole_cv_summary(MD_CV, after, "en").startswith("Rewrote the whole CV: 0 of")


def test_summary_of_a_plain_cv_counts_lines() -> None:
    after = WRAPPED_CV.replace("Frontend Engineer", "Senior Frontend Engineer")
    assert whole_cv_summary(WRAPPED_CV, after, "en") == (
        "Rewrote the whole CV: 1 of 8 lines changed."
    )
    assert whole_cv_summary(WRAPPED_CV, after, "ru") == (
        "Переписал CV целиком: изменено строк — 1 из 8."
    )


def test_summary_in_russian_names_sections() -> None:
    after = MD_CV.replace("- Built A.", "- Built A and B.")
    assert whole_cv_summary(MD_CV, after, "ru") == (
        "Предложил новую версию всего CV (см. карточку ниже). Изменено: Experience."
    )


def test_summary_tells_equal_headings_apart() -> None:
    cv = "# A\n\n## Projects\n- One\n\n## Projects\n- Two\n"
    after = cv.replace("- Two", "- Two, faster")

    summary = whole_cv_summary(cv, after, "en")

    assert summary.endswith("Changed: Projects.")
    assert "reordered" not in summary
