"""A credential written inside escaped text is scrubbed like any other.

Shell commands (`printf 'a\\nb'`) and JSON-escaped output carry several lines,
and their quotes, as written-out escapes on one physical line. The session
record and a room's live frames scrub exactly that text before anyone reads it,
so each `key=value` on such a line has to be found on its own, and a value has
to end where its line or its quote ends, escaped or not.

Asserting on the SECRET's absence, not on `***` being present: a partial match
can do both at once — the reported leak scrubbed the first key and showed the
password after it.
"""

import pytest

from app.core.obs import scrub_secrets

# Assembled so this file does not itself look like a leaked GitHub token.
_GH = "ghp_" + "A1b2C3d4E5f6G7h8I9j0"


@pytest.mark.parametrize(
    ("raw", "secrets"),
    [
        # The reported case: a shell printf that writes two assignments.
        (
            "printf 'GITHUB_TOKEN=" + _GH + '\\npassword=\\"hunter2-fake-test\\"\\n\'',
            [_GH, "hunter2"],
        ),
        ("printf 'TOKEN=first1\\npassword=second2\\n'", ["first1", "second2"]),
        ("token=first1\\tsecret=second2", ["first1", "second2"]),
        ("token=first1\\rpassword=second2", ["first1", "second2"]),
        # An escaped quote opens and closes the value.
        ('password=\\"hunter2\\"', ["hunter2"]),
        # JSON serialised into a string: key and value both in escaped quotes.
        ('{\\"password\\": \\"hunter2\\"}', ["hunter2"]),
        # A shell command inside a JSON string: `\n` escaped once more.
        (
            '{"cmd": "echo TOKEN=first1\\\\nPASSWORD=second2\\\\n"}',
            ["first1", "second2"],
        ),
        # The same inside a repr.
        (
            "ToolCall(input='{\"cmd\": \"printf \\\\'API_KEY=first1\\\\\\\\ndb_password=second2\\\\'\"}')",
            ["first1", "second2"],
        ),
        # Several assignments on one line, plain.
        ("export API_KEY=first1 DB_PASSWORD=second2", ["first1", "second2"]),
        ("API_KEY=first1;SECRET=second2", ["first1", "second2"]),
        # A credential with no key name, right after a written-out newline.
        ("printf 'user\\n" + _GH + "\\n'", [_GH]),
        ("echo 'Authorization:\\nBearer abcdefSECRET'", ["abcdefSECRET"]),
        # Only a lowercase n, t or r after an odd run of backslashes is an
        # escape; any other backslash belongs to the value.
        (r"password=\Nsecret123", ["secret123"]),
        (r"password=\\nsecret123", ["secret123"]),
        (r"password=Ab3\TK9secretTail", ["TK9", "secretTail"]),
        (r"{'password': 'p\\nqsecret'}", ["nqsecret"]),
    ],
)
def test_every_credential_in_escaped_text_is_scrubbed(raw, secrets):
    scrubbed = scrub_secrets(raw)
    for secret in secrets:
        assert secret not in scrubbed, scrubbed


@pytest.mark.parametrize(
    ("raw", "scrubbed"),
    [
        # What surrounds each value is left as it was, so the line still reads.
        (
            "printf 'GITHUB_TOKEN=x1\\npassword=\\\"y2\\\"\\n'",
            "printf 'GITHUB_TOKEN=***\\npassword=\\\"***\\\"\\n'",
        ),
        ('{\\"token\\": \\"x1\\", \\"n\\": 3}', '{\\"token\\": \\"***\\", \\"n\\": 3}'),
        # A backslash that does not start an escape is part of the value.
        ("password=ab\\cd next", "password=*** next"),
    ],
)
def test_scrubbing_escaped_text_keeps_the_rest_of_the_line(raw, scrubbed):
    assert scrub_secrets(raw) == scrubbed


@pytest.mark.parametrize(
    "raw",
    [
        "status_code=500\\nmax_tokens=4096\\ttotal_tokens=12",
        '{\\"max_tokens\\": 4096, \\"status_code\\": 500}',
        "printf 'rows=3\\nelapsed_ms=12\\n'",
        "printf 'line one\\nline two\\tcol\\n'",
        "C:\\\\Users\\\\me\\\\tokens.txt",
    ],
)
def test_ordinary_escaped_text_survives(raw):
    """Over-scrubbing costs the thing these reports exist to provide."""
    assert scrub_secrets(raw) == raw
