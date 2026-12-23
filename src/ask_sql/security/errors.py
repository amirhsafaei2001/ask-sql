from enum import StrEnum


class Reason(StrEnum):
    EMPTY = "empty"
    TOO_LONG = "too_long"
    SYNTAX = "syntax"
    MULTIPLE_STATEMENTS = "multiple_statements"
    NOT_SELECT = "not_select"
    PARAMETERS = "parameters"
    FORBIDDEN_DATA = "forbidden_data"
    FORBIDDEN_FUNCTION = "forbidden_function"
    FORBIDDEN_ACTION = "forbidden_action"


class QueryRejected(Exception):
    """The query breaks a security rule and was not run."""

    def __init__(self, reason: Reason, message: str):
        super().__init__(message)
        self.reason = reason


class QueryFailed(Exception):
    """An allowed query could not finish: wrong name, time limit, damaged file..."""

    def __init__(self, message: str, *, timed_out: bool = False):
        super().__init__(message)
        self.timed_out = timed_out
