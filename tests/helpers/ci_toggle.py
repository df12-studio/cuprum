"""Read the estate Ubicloud toggle through a runner declaration."""

from __future__ import annotations

import re

#: The estate toggle, a repository Actions variable that sends a lane to its
#: hosted arm when set to `off`. Placement is read as if it were absent: the
#: lane's own guard still decides who is hosted, and `off` is an operator
#: switch the reader does not model. A lane no fork reaches carries the toggle
#: alone, and reads as the literal owned label.
_TOGGLE_ALONE = re.compile(
    r"\A\$\{\{\s*vars\.UBICLOUD_RUNNERS\s*==\s*'off'\s*&&\s*'[^']+'"
    r"\s*\|\|\s*'(?P<owned>[^']+)'\s*\}\}\Z"
)
_TOGGLE_TERM = re.compile(r"vars\.UBICLOUD_RUNNERS\s*==\s*'off'\s*\|\|\s*")


def without_toggle(text: str) -> str:
    """Return the runner declaration with the estate toggle read through."""
    alone = _TOGGLE_ALONE.match(text)
    if alone is not None:
        return alone.group("owned")
    return _TOGGLE_TERM.sub("", text)
