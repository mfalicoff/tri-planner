"""A session's id as one part of a URL: ``{session_id:sid}`` in a route's path.

A session of the week's own plan has a plain id ("run-1"); one of another plan carries that plan's id before a slash
("plan-2/run-1", `sessions.PLAN_SEP`), which a route's usual ``{session_id}`` doesn't take. This takes both, and
nothing else with a slash: "run-1/workout.fit" is the session "run-1" and the rest of the path, since only a plan's
id starts with "plan-" (`sessions.PLAN_PREFIX`). A module whose routes use it imports this one first.
"""

from starlette.convertors import Convertor, register_url_convertor

from ..planning.sessions import PLAN_PREFIX, PLAN_SEP


class SessionId(Convertor[str]):
    regex = rf"(?:{PLAN_PREFIX}[^/]+{PLAN_SEP})?[^/]+"

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("sid", SessionId())
