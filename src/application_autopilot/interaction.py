"""How the application helper asks the user something.

In Terminal the questions are plain prompts. When the dashboard runs an
application session (``apply_session.py``), the handler is replaced so every
question appears in the UI as buttons, and the answer comes back from a click.
"""

from __future__ import annotations

from typing import Callable

Option = tuple[str, str]  # (key, label)


class ApplicationSkipped(RuntimeError):
    """The user chose to skip the current application; the session continues with the next one."""


class SubmitRequested(BaseException):
    """The user pressed Submit in the dashboard's form helper while the runner was waiting on the form.

    Raised only from a wait the runner marked as submit-ready (``SUBMIT_WAIT["ready"]``), so it can
    never unwind out of an unrelated question such as "open the application?".
    """


SUBMIT_WAIT = {"ready": False}  # True while the runner waits on the form and accepts the helper's Submit
SUBMIT_NOW = "\x00submit-now"


def wait_on_form(prompt: str) -> str:
    """``input(prompt)``, but the dashboard's Submit button may answer it (returns ``SUBMIT_NOW``)."""
    SUBMIT_WAIT["ready"] = True
    try:
        return input(prompt)
    except SubmitRequested:
        return SUBMIT_NOW
    finally:
        SUBMIT_WAIT["ready"] = False


def _terminal_choice(question: str, options: list[Option], *, allow_remember: bool = False, context: str = "") -> tuple[str, bool]:
    if context:
        print(context)
    print(question)
    for index, (_, label) in enumerate(options, start=1):
        print(f"  {index}) {label}")
    hint = f"Type 1–{len(options)}" + (" (add R to remember for this website, e.g. 2R)" if allow_remember else "") + ": "
    while True:
        raw = input(hint).strip().upper()
        remember = allow_remember and raw.endswith("R")
        number = raw[:-1] if remember else raw
        if number.isdigit() and 1 <= int(number) <= len(options):
            return options[int(number) - 1][0], remember
        print("Please type one of the numbers shown.")


def _terminal_notice(message: str) -> None:
    print(message)


HANDLERS: dict[str, Callable] = {"choice": _terminal_choice, "notice": _terminal_notice}


def ask_choice(question: str, options: list[Option], *, allow_remember: bool = False, context: str = "") -> tuple[str, bool]:
    """Ask the user to pick one option. Returns (key, remember)."""
    return HANDLERS["choice"](question, options, allow_remember=allow_remember, context=context)


def notice(message: str) -> None:
    HANDLERS["notice"](message)
