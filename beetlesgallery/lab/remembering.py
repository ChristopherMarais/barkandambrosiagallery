"""
A form asks once what people wrote in a field before, or which species a name is, and a table asks that again for each of its rows (tables.py).
Nobody updates anything while a table is looked at, so the first answer is right for all of them. What is left of a text without its capitals and
accents is worked out once too: each new place is compared with all that there are.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

_answers = ContextVar("lab_answers", default=None)


@contextmanager
def remembering():
    before = _answers.set({})
    try:
        yield
    finally:
        _answers.reset(before)


def asked_once(ask):
    """This function, but while somebody is `remembering` it looks something up only once. Nobody may change what it returns."""
    @wraps(ask)
    def answer(*about):
        answers = _answers.get()
        if answers is None:
            return ask(*about)
        if (ask, about) not in answers:
            answers[ask, about] = ask(*about)
        return answers[ask, about]
    return answer
