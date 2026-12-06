"""Redact secrets from text before it is stored.

`scan` replaces what looks like a credential with `[REDACTED]`: private key blocks, Authorization
and Bearer headers, the value in `NAME=value` or `"name": "value"` when the name says it is a
secret (env dumps, config files), a password in a URL, the token formats of GitHub, Slack,
OpenAI, Anthropic, AWS, Google, GitLab, npm and Hugging Face, JSON web tokens, and any long
random-looking token. It errs towards redacting too much. Scanning the output again changes
nothing.
"""

import math
import re
from collections import Counter

REDACTED = "[REDACTED]"

_QUOTE = r"""\\?["']?"""  # a quote, possibly escaped by the JSON that holds the text
_VALUE = r"""\\?(?:(?:"[^"\n]*"|'[^'\n]*')[^\s"'\\]*|[^\s"'\\]+)"""
_UPPER = r"[A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?|AUTH)[A-Z0-9_]*"
_LOWER = (
    r"(?i:[\w.-]*(?:token(?!s)|secret|passw(?:or)?d|credential|api[_-]?key|access[_-]?key"
    r"|private[_-]?key)[\w.-]*)"
)

# A rule with a group keeps it: the name or the scheme in front of the secret.
_RULES = [
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY[A-Z ]*-----"
        r".*?(?:-----END [A-Z ]*PRIVATE KEY[A-Z ]*-----|\Z)",
        re.DOTALL,
    ),
    re.compile(
        rf"(\bauthorization{_QUOTE}\s*[:=]\s*{_QUOTE})(?:(?:bearer|basic|token)\s+)?[^\s\"'\\,;]+",
        re.IGNORECASE,
    ),
    re.compile(r"(\bbearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(rf"((?:{_UPPER}|{_LOWER}){_QUOTE}\s*[:=]\s*){_VALUE}"),
    re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s/:@\"']+:)[^\s/@\"']+(?=@)"),
    re.compile(
        r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}"
    ),
    re.compile(r"xox[abposr]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{30,}"),
    re.compile(r"(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"),
]
_TOKEN = re.compile(r"[A-Za-z0-9+/_=-]{32,}")
_MIN_ENTROPY = 4.0  # bits per character: hex hashes stay below it
_WORD = re.compile(r"[A-Z]*[a-z0-9_.-]*")  # a file or folder name: `Documents`, `agent-ae67a91a`


def _entropy(text: str) -> float:
    return -sum(n / len(text) * math.log2(n / len(text)) for n in Counter(text).values())


def _random_looking(token: str) -> bool:
    mixed = any(c.isupper() for c in token) and any(c.islower() for c in token)
    path = all(_WORD.fullmatch(part) for part in token.split("/") if part)
    return (
        mixed and any(c.isdigit() for c in token) and not path and _entropy(token) >= _MIN_ENTROPY
    )


def scan(text: str) -> str:
    """`text` with every secret it holds replaced by `[REDACTED]`."""
    for rule in _RULES:
        text = rule.sub(lambda m: (m.group(1) if m.re.groups else "") + REDACTED, text)
    return _TOKEN.sub(lambda m: REDACTED if _random_looking(m.group()) else m.group(), text)
