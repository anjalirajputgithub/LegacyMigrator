"""Keep local credentials and control characters out of diagnostics."""

import os
import re

_SECRET_NAME = re.compile(r"(?:^|_)(?:TOKEN|PASSWORD|PASSWD|SECRET|API_KEY|PRIVATE_KEY)(?:_|$)", re.IGNORECASE)
_SECRET_VALUE = re.compile(
    r"(?i)\b(?:gsk_[\w-]+|(?:github_pat_|gh[pousr]_)[\w-]+|bearer[ \t]+[\w.+/=-]+)"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def safe_diagnostic(text: str, limit: int) -> str:
    secrets = sorted({
        value for name, value in os.environ.items() if len(value) >= 4 and _SECRET_NAME.search(name)
    }, key=len, reverse=True)
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return _CONTROL.sub("", _SECRET_VALUE.sub("[redacted]", text))[-limit:]
