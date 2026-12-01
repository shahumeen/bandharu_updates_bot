"""Validation of Telegram Mini App ``initData``.

See https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
"""

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


class InitDataError(Exception):
    """Raised when initData is missing, tampered with or expired."""


def validate_init_data(init_data: str, bot_token: str, max_age_seconds: int = 86400) -> dict:
    """Verify ``initData`` was signed by Telegram for this bot.

    Returns the parsed fields, with ``user`` decoded from JSON.
    Raises InitDataError when the signature is wrong or the data is too old.
    """
    if not init_data:
        raise InitDataError("missing init data")
    if not bot_token:
        raise InitDataError("bot token not configured")

    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise InitDataError("malformed init data") from exc

    fields = dict(pairs)
    received_hash = fields.pop("hash", None)
    if not received_hash:
        raise InitDataError("missing hash")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        raise InitDataError("bad signature")

    try:
        auth_date = int(fields.get("auth_date", "0"))
    except ValueError as exc:
        raise InitDataError("bad auth_date") from exc
    if max_age_seconds and time.time() - auth_date > max_age_seconds:
        raise InitDataError("init data expired")

    if "user" in fields:
        try:
            fields["user"] = json.loads(fields["user"])
        except ValueError as exc:
            raise InitDataError("bad user json") from exc
    return fields


def sign_init_data(fields: dict, bot_token: str) -> str:
    """Build a signed initData string. Used by tests and local development."""
    from urllib.parse import urlencode

    data = {k: (json.dumps(v) if isinstance(v, dict) else str(v)) for k, v in fields.items()}
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)
