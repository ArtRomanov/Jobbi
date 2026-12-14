"""Application-wide error handler for the Telegram bot.

Without one, PTB logs every transient network blip (httpx.ReadError while
long polling, timeouts) as "No error handlers are registered" plus a full
traceback. Here transient network errors become one WARNING line; anything
else stays an ERROR with its traceback so real bugs remain visible.
"""

import logging
import re

from telegram import Update
from telegram.error import BadRequest, NetworkError, RetryAfter
from telegram.ext import ContextTypes

__all__ = ["handle_error", "redact_token"]

logger = logging.getLogger(__name__)

# Bot API URLs embed the token as /bot<id>:<secret>/; httpx error messages
# can echo such URLs.
_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")


def redact_token(text: str) -> str:
    return _TOKEN_RE.sub("bot<redacted>", text)


class _RedactTracebackFilter(logging.Filter):
    """Pre-render the traceback with the token redacted: handlers reuse
    record.exc_text instead of formatting exc_info again."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and not record.exc_text:
            text = logging.Formatter().formatException(record.exc_info)
            record.exc_text = redact_token(text)
        return True


logger.addFilter(_RedactTracebackFilter())


def _is_transient(error: BaseException | None) -> bool:
    # BadRequest subclasses NetworkError but means our request was wrong.
    if isinstance(error, BadRequest):
        return False
    return isinstance(error, NetworkError | RetryAfter)


def _describe_update(update: object) -> str:
    """Update id and chat type only: never the payload or message text."""
    if not isinstance(update, Update):
        return "update=None"
    chat_type = update.effective_chat.type if update.effective_chat else None
    return f"update_id={update.update_id} chat_type={chat_type}"


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    where = _describe_update(update)
    if _is_transient(error):
        logger.warning(
            "Transient Telegram error (%s): %s [%s]",
            type(error).__name__,
            redact_token(str(error)),
            where,
        )
        return
    logger.error(
        "Unhandled bot error (%s) [%s]",
        type(error).__name__,
        where,
        exc_info=error,
    )
