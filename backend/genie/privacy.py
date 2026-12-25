import json
import re

REDACTED = "[REDACTED]"

SENSITIVE_KEYS = {
    "token",
    "bearertoken",
    "accesstoken",
    "refreshtoken",
    "authorization",
    "password",
    "apikey",
    "clientsecret",
    "secretkey",
    "confirmationid",
    "approvaltoken",
    "groupplantoken",
    "invitetoken",
    "invitedigest",
    "plandigest",
    "innertoken",
    "confirmationciphertext",
    "confirmationdigest",
    "tokendigest",
}

BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_+/=-]+")


def redact_payload(value):
    if isinstance(value, dict):
        result = {}

        for key, item in value.items():
            key_name = str(key)

            normalized = re.sub(
                r"[^a-z0-9]",
                "",
                key_name.lower(),
            )

            result[key_name] = REDACTED if normalized in SENSITIVE_KEYS else redact_payload(item)

        return result

    if isinstance(value, (list, tuple)):
        return [redact_payload(item) for item in value]

    if isinstance(value, str):
        return BEARER_PATTERN.sub(
            "Bearer [REDACTED]",
            value,
        )

    return value


def sanitize_event_payload(payload: dict) -> dict:
    sanitized = redact_payload(payload)

    encoded = json.dumps(
        sanitized,
        allow_nan=False,
        ensure_ascii=False,
    )

    if len(encoded.encode("utf-8")) > 128 * 1024:
        raise ValueError("Event payload exceeds the permitted size")

    return sanitized
