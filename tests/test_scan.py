import string

from hypothesis import given, strategies as st

from damascus.scan import REDACTED, scan

ALNUM = string.ascii_letters + string.digits


def token(prefix: str, alphabet: str, low: int, high: int) -> st.SearchStrategy[str]:
    return st.text(alphabet=alphabet, min_size=low, max_size=high).map(prefix.__add__)


def random_looking() -> st.SearchStrategy[str]:
    """Distinct characters, so the entropy is high, with an upper case letter, a lower case
    letter and a digit, as a generated key has."""
    return (
        st.lists(st.sampled_from(ALNUM + "+/"), min_size=32, max_size=60, unique=True)
        .map("".join)
        .filter(lambda s: any(c.isupper() for c in s) and any(c.isdigit() for c in s))
        .filter(lambda s: any(c.islower() for c in s))
    )


# Each strategy makes a secret; the template is the text it appears in.
SECRETS = [
    (token("ghp_", ALNUM, 36, 40), "{}"),
    (token("github_pat_", ALNUM + "_", 40, 80), "git clone https://x:{}"),
    (token("xoxb-", ALNUM + "-", 20, 50), "{}"),
    (token("sk-", ALNUM + "-_", 20, 80), "key {}"),
    (token("AKIA", string.ascii_uppercase + string.digits, 16, 16), "{}"),
    (token("AIza", ALNUM + "-_", 35, 35), "{}"),
    (token("hf_", ALNUM, 30, 40), "{}"),
    (token("", ALNUM + "._~+/=-", 8, 60), "Authorization: Bearer {}"),
    (token("", ALNUM + "._~+/=-", 8, 60), "curl -H 'authorization: bearer {}'"),
    (token("", ALNUM + "!@#$%^&*", 12, 30), "export STRIPE_SECRET={}"),
    (token("", ALNUM + "!@#$%^&*", 12, 30), "db_password: {}"),
    (token("", ALNUM + "!@#$%^&*", 12, 30), '{{"api_key": "{}"}}'),
    (token("", ALNUM, 12, 30), "postgresql://admin:{}@db:5432/app"),
    (random_looking(), "{}"),
]
GAP = st.text(alphabet=" \n\t:,;()[]{}<>'\"`.!?")


@st.composite
def planted(draw: st.DrawFn) -> tuple[str, str]:
    """Text with a secret in it, and the secret."""
    strategy, template = draw(st.sampled_from(SECRETS))
    secret = draw(strategy)
    return draw(GAP) + template.format(secret) + draw(GAP), secret


@given(planted())
def test_no_secret_survives_the_scan(case: tuple[str, str]) -> None:
    text, secret = case
    assert secret not in scan(text)


@given(st.text() | planted().map(lambda case: case[0]))
def test_scanning_twice_changes_nothing(text: str) -> None:
    assert scan(scan(text)) == scan(text)


def test_a_private_key_block_goes_whole_and_the_text_around_it_stays() -> None:
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\nabc\n-----END RSA PRIVATE KEY-----"
    assert scan(f"before\n{key}\nafter") == f"before\n{REDACTED}\nafter"
    assert scan("x -----BEGIN PRIVATE KEY-----\nMIIE") == f"x {REDACTED}"  # cut off


def test_ordinary_text_is_left_alone() -> None:
    text = (
        "pytest tests/test_x.py::test_name -x\n"
        "commit 3941ba9d1d7171c9e5b0f6a4c1c3b2e7a8d9f001 max_tokens=4096\n"
        "/Users/someone/Documents/github/project/src/damascus/migrations/0001_session_events.sql\n"
        "550e8400-e29b-41d4-a716-446655440000 sorted(rows, key=len)"
    )
    assert scan(text) == text
