"""Bot error handler: transient network errors are one warning, the rest
stay errors with a traceback, and the bot token never reaches the log."""

import logging
from types import SimpleNamespace

import httpx
import pytest
from telegram import Chat, Message, Update, User
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

from app.bot.__main__ import build_application
from app.bot.errors import handle_error, redact_token

LOGGER = "app.bot.errors"
TOKEN = "123456:SECRET-TOKEN_abc"
TOKEN_URL = f"https://api.telegram.org/bot{TOKEN}/getUpdates"


def _context(error: BaseException) -> SimpleNamespace:
    return SimpleNamespace(error=error)


def _raised(error: BaseException) -> BaseException:
    """Give the error a real traceback, as PTB passes it."""
    try:
        raise error
    except BaseException as exc:  # noqa: BLE001 - re-returned for the test
        return exc


def _update() -> Update:
    chat = Chat(id=42, type=Chat.PRIVATE)
    message = Message(
        message_id=1,
        date=None,  # type: ignore[arg-type]
        chat=chat,
        from_user=User(id=7, first_name="A", is_bot=False),
        text="my private message text",
    )
    return Update(update_id=99, message=message)


@pytest.mark.parametrize(
    "error",
    [
        NetworkError("httpx.ReadError: "),
        TimedOut(),
        RetryAfter(5),
    ],
)
async def test_transient_error_is_one_warning_without_traceback(error, caplog):
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await handle_error(None, _context(_raised(error)))

    records = [r for r in caplog.records if r.name == LOGGER]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is None
    assert type(error).__name__ in records[0].getMessage()
    assert "Traceback" not in caplog.text


async def test_wrapped_httpx_error_is_transient(caplog):
    try:
        try:
            raise httpx.ReadError("read failed")
        except httpx.ReadError as inner:
            raise NetworkError(f"httpx.ReadError: {inner}") from inner
    except NetworkError as exc:
        error = exc

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await handle_error(None, _context(error))

    assert [r.levelno for r in caplog.records] == [logging.WARNING]


async def test_other_exception_is_error_with_traceback(caplog):
    error = _raised(ValueError("boom"))
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await handle_error(_update(), _context(error))

    records = [r for r in caplog.records if r.name == LOGGER]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert records[0].exc_info is not None
    assert records[0].exc_info[1] is error
    assert "Traceback" in caplog.text


async def test_bad_request_is_not_treated_as_transient(caplog):
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await handle_error(None, _context(_raised(BadRequest("Message is too long"))))

    assert [r.levelno for r in caplog.records] == [logging.ERROR]


async def test_update_logged_by_id_and_chat_type_only(caplog):
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await handle_error(_update(), _context(_raised(TimedOut())))

    assert "update_id=99" in caplog.text
    assert "chat_type=private" in caplog.text
    assert "my private message text" not in caplog.text
    assert "42" not in caplog.text


def test_redact_token_replaces_bot_token_in_url():
    redacted = redact_token(f"Request to {TOKEN_URL} failed")
    assert "SECRET-TOKEN" not in redacted
    assert "123456" not in redacted
    assert "bot<redacted>/getUpdates" in redacted


async def test_warning_line_never_contains_token(caplog):
    error = _raised(NetworkError(f"httpx.ConnectError: {TOKEN_URL}"))
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await handle_error(None, _context(error))

    assert "SECRET-TOKEN" not in caplog.text
    assert "bot<redacted>" in caplog.text


async def test_error_traceback_never_contains_token(caplog):
    error = _raised(RuntimeError(f"failed calling {TOKEN_URL}"))
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await handle_error(None, _context(error))

    formatted = "\n".join(
        logging.Formatter("%(message)s").format(r) for r in caplog.records
    )
    assert "Traceback" in formatted
    assert "SECRET-TOKEN" not in formatted
    assert "SECRET-TOKEN" not in caplog.text


def test_build_application_registers_error_handler(monkeypatch):
    monkeypatch.setattr(
        "app.bot.__main__.get_settings",
        lambda: SimpleNamespace(TELEGRAM_BOT_TOKEN=TOKEN),
    )
    monkeypatch.setattr("app.bot.__main__.register_summary_jobs", lambda app: None)
    app = build_application()
    assert handle_error in app.error_handlers
