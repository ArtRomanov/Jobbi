"""Checks on a whole-CV edit (`replace_all`) the chat model proposes.

Pure helpers, no model call, no database:
- `spurious_markup_lines` finds lines where the model only added a list or
  heading marker ("* ", "- ", "• ", "# ", "> ") to a line that, in the CV it
  saw, continues the paragraph or bullet above it. On Accept that marker
  would split the paragraph into a stray bullet (a live chat turned "…shows\\n
  a clinician's profile…" into "…shows\\n* a clinician's profile…").
  `strip_spurious_markup` puts those lines back exactly as they were.
- `WHOLE_CV_MAX_CHARS` is the character budget of a CV that fits
  `MAX_CV_PAGES` A4 pages in the app's PDF export.
- `whole_cv_summary` is the reply text the server writes when the model sent
  a whole-CV card with no text: the sections it changed (or line counts).
"""

import difflib
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.services.chat_guard_notes import Language
from app.services.chat_tools import CvEdit
from app.services.cv_structure import heading_level_and_text

MAX_CV_PAGES = 2
# Characters of CV text that fit MAX_CV_PAGES A4 pages in the "Export PDF"
# renderer (frontend `features/cv-pdf`: @react-pdf, Noto Sans 9.5 pt, line
# height 1.15, 12 mm margins). Measured 2026-12 by rendering CVs through that
# same document component and growing each text line by line until it took
# a third page: Markdown CVs in the structure rules' shape (header, summary,
# skills, 7-14 roles of "- **Action:** result. **Scope:** …" bullets) fit 2
# pages at 10 110-11 096 characters (about 5 000-5 500 a page); a hard-wrapped
# plain-text CV at 10 282 (that 15 228-character CV renders to 3 pages). The
# budget sits about 10% under the smallest 2-page fit; the card's page-count
# badge (frontend) renders the real thing. Re-measure when the PDF layout
# changes.
WHOLE_CV_MAX_CHARS = 9_000

# Markers a line may open with: bullets, headings, a quote mark.
_MARKUP_PREFIX = re.compile(r"^[ \t]*(?:(?:[-*+•]|#{1,6}|>)[ \t]+)+")
# A wrapped line breaks mid-sentence: the line above has no closing mark and
# is long (a hard wrap, not a short list item such as "Python").
_SENTENCE_END = (".", "!", "?", ":", ";")
_MIN_WRAPPED_LINE_CHARS = 40


def _is_continuation(lines: Sequence[str], i: int) -> bool:
    """Line `i` continues the paragraph or bullet on the line above it.

    Conservative: the line above is long, not blank, not a heading and ends
    mid-sentence, and this line starts with a lowercase letter and no marker.
    """
    if i == 0:
        return False
    above, line = lines[i - 1].strip(), lines[i].strip()
    if (
        len(above) < _MIN_WRAPPED_LINE_CHARS
        or above.endswith(_SENTENCE_END)
        or heading_level_and_text(lines[i - 1]) is not None
    ):
        return False
    return bool(line) and line[0].islower() and _MARKUP_PREFIX.match(lines[i]) is None


# The user asked to turn text into bullets or a list: markers on wrapped
# lines are then what they want. Only conversion phrasing counts, so editing
# bullets ("make the bullets stronger", "усили пункты") or "list the changes"
# does not (EN/RU).
_WITHIN_CLAUSE = r"[^.!?\n]{0,60}?"
_ASKS_FOR_LIST = re.compile(
    # EN: "turn / convert / format / make / rewrite / put … into / as / to a
    # (bulleted / bullet / numbered) list", "… as bullets / bullet points".
    r"\b(?:turn|convert|format|make|rewrite|put|change|split|break)\w*\b"
    + _WITHIN_CLAUSE
    + r"\b(?:into|as|to|in)\s+(?:an?\s+)?(?:bulleted\s+|bullet(?:-point)?\s+|"
    r"numbered\s+)?(?:list|bullets|bullet[- ]points)\b|"
    r"\bmake\s+(?:it|them|this|that)\s+bulleted\b|"
    r"\bbullet[- ]point\s+(?:it|them|this|that)\b|"
    r"\bitemi[sz]e\w*|"
    # RU: "списком", "в виде списка", "маркированный", "оформи / распиши /
    # перепиши … пунктами / по пунктам", "разбей … на пункты".
    r"(?<![а-яё])списком(?![а-яё])|в виде списка|(?<![а-яё])маркированн[а-яё]*|"
    r"(?<![а-яё])(?:оформ|распиш|перепиш|разбе|разбит|разбив)[а-яё]*"
    + _WITHIN_CLAUSE
    + r"(?:пунктами|по пунктам|на пункты)(?![а-яё])",
    re.IGNORECASE,
)


def asks_for_list(user_message: str) -> bool:
    """The user's latest message asks for bullets or a list."""
    return _ASKS_FOR_LIST.search(user_message) is not None


def _unmarked(line: str) -> str | None:
    """The line's text without its leading markers; None if it has none."""
    found = _MARKUP_PREFIX.match(line)
    return line[found.end() :].strip() if found else None


def _spurious_pairs(before: str, after: str) -> list[tuple[int, int]]:
    """(after line, before line) of each continuation that only gained a marker."""
    old, new = before.split("\n"), after.split("\n")
    matcher = difflib.SequenceMatcher(
        None, [s.strip() for s in old], [s.strip() for s in new], autojunk=False
    )
    pairs: list[tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "replace":
            continue
        continuations = {
            old[i].strip(): i for i in range(i1, i2) if _is_continuation(old, i)
        }
        for j in range(j1, j2):
            text = _unmarked(new[j])
            if text and (i := continuations.get(text)) is not None:
                pairs.append((j, i))
    return pairs


def spurious_markup_lines(
    before: str, after: str, *, user_message: str = ""
) -> list[int]:
    """Line numbers (0-based) of `after` that only added a marker to a line
    continuing a paragraph or bullet of `before`.

    None when the user's latest message asked for bullets or a list.
    """
    if asks_for_list(user_message):
        return []
    return [j for j, _ in _spurious_pairs(before, after)]


def strip_spurious_markup(before: str, after: str, *, user_message: str = "") -> str:
    """`after` with each such line put back as its text is in `before`.

    Only lines whose text is otherwise identical change, so this never adds or
    drops a word: the safest fix when the model's retry repeats the mistake.
    Each line keeps the line ending of `after` (a CRLF CV's "\\r" does not
    leak into an LF reply). Nothing changes when the user asked for a list.
    """
    if asks_for_list(user_message):
        return after
    pairs = _spurious_pairs(before, after)
    if not pairs:
        return after
    old, new = before.split("\n"), after.split("\n")
    for j, i in pairs:
        ending = "\r" if new[j].endswith("\r") else ""
        new[j] = old[i].removesuffix("\r") + ending
    return "\n".join(new)


@dataclass(frozen=True, slots=True)
class WholeCvCheck:
    """What a whole-CV edit needs fixed: spurious markers, length."""

    spurious_lines: int
    chars: int

    @property
    def over_budget(self) -> bool:
        return self.chars > WHOLE_CV_MAX_CHARS

    @property
    def needs_retry(self) -> bool:
        return self.spurious_lines > 0 or self.over_budget


def check_whole_cv(before: str, after: str, *, user_message: str = "") -> WholeCvCheck:
    spurious = spurious_markup_lines(before, after, user_message=user_message)
    return WholeCvCheck(spurious_lines=len(spurious), chars=len(after))


def whole_edit(edits: Sequence[CvEdit]) -> CvEdit | None:
    """The reply's replace_all edit (always its only edit), or None."""
    return edits[0] if len(edits) == 1 and edits[0].op == "replace_all" else None


# ---------------------------------------------------------------------------
# Texts
# ---------------------------------------------------------------------------

_RETRY_HEAD = (
    "Your replace_all above did not reach the user yet: it needs one more pass."
)
_RETRY_MARKUP = (
    ' It adds list or heading markers ("* ", "- ", "#") to {count} line(s) '
    "that continue a paragraph or bullet in the CV; keep such lines exactly "
    "as they are in the CV."
)
_RETRY_LENGTH = (
    " It is {chars} characters; the whole CV must be at most {max_chars} "
    "({pages} A4 pages). Shorten it: cut older roles to their key bullets, "
    "merge similar bullets, drop repetition. Never invent facts."
)
_RETRY_TAIL = (
    " Propose the whole CV again with ONE replace_all call, keeping your "
    "other changes, and list them in your reply text, one line per changed "
    "section. Do not repeat your earlier text."
)


def whole_cv_retry_nudge(check: WholeCvCheck) -> str:
    """The system message for the one retry of a whole-CV edit."""
    nudge = _RETRY_HEAD
    if check.spurious_lines:
        nudge += _RETRY_MARKUP.format(count=check.spurious_lines)
    if check.over_budget:
        nudge += _RETRY_LENGTH.format(
            chars=check.chars, max_chars=WHOLE_CV_MAX_CHARS, pages=MAX_CV_PAGES
        )
    return nudge + _RETRY_TAIL


LENGTH_WARNING: dict[Language, str] = {
    "en": (
        "This version is {chars} characters, more than the about {max_chars} "
        "that fit on {pages} A4 pages."
    ),
    "ru": (
        "В этой версии {chars} символов — больше примерно {max_chars}, "
        "которые помещаются на {pages} страницы A4."
    ),
}


def length_warning(after: str, language: Language) -> str | None:
    """The card warning for a whole CV over the budget; None when it fits."""
    if len(after) <= WHOLE_CV_MAX_CHARS:
        return None
    return LENGTH_WARNING[language].format(
        chars=len(after), max_chars=WHOLE_CV_MAX_CHARS, pages=MAX_CV_PAGES
    )


_SUMMARY: dict[Language, dict[str, str]] = {
    "en": {
        "head": "Proposed a new version of the whole CV (see the card below).",
        "changed": "Changed: {names}.",
        "added": "Added: {names}.",
        "removed": "Removed: {names}.",
        "moved": "Sections reordered.",
        "lines": "Rewrote the whole CV: {changed} of {total} lines changed.",
        "header": "Header",
    },
    "ru": {
        "head": "Предложил новую версию всего CV (см. карточку ниже).",
        "changed": "Изменено: {names}.",
        "added": "Добавлено: {names}.",
        "removed": "Удалено: {names}.",
        "moved": "Порядок разделов изменён.",
        "lines": "Переписал CV целиком: изменено строк — {changed} из {total}.",
        "header": "Шапка",
    },
}


@dataclass(frozen=True, slots=True)
class _Section:
    title: str
    body: str


def _sections(cv: str, header: str) -> list[_Section]:
    """The CV split at its `## ` headings; the text before the first one is
    `header`. Blank lines at a section's edges do not count."""
    sections: list[_Section] = []
    title, lines = header, []
    for line in cv.replace("\r\n", "\n").split("\n"):
        heading = heading_level_and_text(line)
        if heading is not None and heading[0] == 2:
            sections.append(_Section(title, "\n".join(lines).strip()))
            title, lines = heading[1], []
        else:
            lines.append(line.rstrip())
    sections.append(_Section(title, "\n".join(lines).strip()))
    return sections


SectionKey = tuple[str, int]


def _keyed(sections: Sequence[_Section]) -> dict[SectionKey, _Section]:
    """Sections by (heading, case-blind; its occurrence among equal headings),
    in document order: two "## Projects" sections stay two sections."""
    seen: dict[str, int] = {}
    keyed: dict[SectionKey, _Section] = {}
    for section in sections:
        title = " ".join(section.title.split()).casefold()
        index = seen.get(title, 0)
        seen[title] = index + 1
        keyed[(title, index)] = section
    return keyed


def _line_counts(before: str, after: str) -> tuple[int, int]:
    """(changed, total) non-blank lines of `after` against `before`."""
    old = [s.strip() for s in before.split("\n") if s.strip()]
    new = [s.strip() for s in after.split("\n") if s.strip()]
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    changed = sum(
        max(i2 - i1, j2 - j1)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    )
    return changed, len(new)


def whole_cv_summary(before: str, after: str, language: Language) -> str:
    """A short reply for a whole-CV card the model sent without any text.

    With `## ` sections in the new CV: the sections changed, added and
    removed (matched by heading, case-blind, and by which of equal headings
    it is). Without (or with no section
    named): the number of changed lines.
    """
    texts = _SUMMARY[language]
    old = _sections(before, texts["header"])
    new = _sections(after, texts["header"])
    has_sections = len(new) > 1
    old_keyed, new_keyed = _keyed(old), _keyed(new)
    changed = [
        s.title
        for k, s in new_keyed.items()
        if k in old_keyed and old_keyed[k].body != s.body
    ]
    added = [s.title for k, s in new_keyed.items() if k not in old_keyed]
    removed = [s.title for k, s in old_keyed.items() if k not in new_keyed]
    common = [k for k in new_keyed if k in old_keyed]
    moved = common != [k for k in old_keyed if k in new_keyed]

    parts: list[str] = []
    if has_sections:
        for kind, names in (
            ("changed", changed),
            ("added", added),
            ("removed", removed),
        ):
            if names:
                parts.append(texts[kind].format(names=", ".join(names)))
        if moved:
            parts.append(texts["moved"])
    if not parts:
        count, total = _line_counts(before, after)
        return texts["lines"].format(changed=count, total=total)
    return " ".join([texts["head"], *parts])
