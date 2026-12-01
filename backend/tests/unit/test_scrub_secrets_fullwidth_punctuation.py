"""A credential's value ends at the full-width punctuation written after it.

Chinese text puts ，。；：、）」 and the like straight after a value with no
space. The scrubber hides the value and must leave that punctuation, and the
words after it, where they were — otherwise the sentence a reader needs loses
its next clause along with the secret.
"""

import pytest

from app.core.obs import scrub_secrets

# Assembled so this file does not itself look like a leaked GitHub token.
_GH = "ghp_" + "A1b2C3d4E5f6G7h8I9j0"


@pytest.mark.parametrize(
    ("raw", "scrubbed"),
    [
        # The reported case.
        (f"GITHUB_TOKEN={_GH}；第 2 到", "GITHUB_TOKEN=***；第 2 到"),
        ("password=hunter2，然后重试", "password=***，然后重试"),
        ("token=abc123。下一步", "token=***。下一步"),
        ("（api_key=abc123）里", "（api_key=***）里"),
        ("secret=abc123、token=def456", "secret=***、token=***"),
        ("password=abc123：失败", "password=***：失败"),
        ("「token=abc123」", "「token=***」"),
        ("“password=abc123”", "“password=***”"),
    ],
)
def test_a_value_ends_at_fullwidth_punctuation(raw, scrubbed):
    assert scrub_secrets(raw) == scrubbed


@pytest.mark.parametrize(
    ("raw", "scrubbed"),
    [
        # What already ended a value still does.
        (
            "printf 'TOKEN=abc\\npassword=\\\"x1\\\"'",
            "printf 'TOKEN=***\\npassword=\\\"***\\\"'",
        ),
        ("TOKEN=abc\\tnext", "TOKEN=***\\tnext"),
        ("TOKEN=abc\\rnext", "TOKEN=***\\rnext"),
        # A value with no punctuation after it is still hidden whole, and so is
        # one holding a full-width character a typed password can contain.
        ("password=hunter＠2024secret next", "password=*** next"),
        ("password=ab！cd～ef—gh next", "password=*** next"),
        ("password=abc123第二段", "password=***"),
    ],
)
def test_ascii_ends_still_hold(raw, scrubbed):
    assert scrub_secrets(raw) == scrubbed
