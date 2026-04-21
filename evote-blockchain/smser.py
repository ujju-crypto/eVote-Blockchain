from __future__ import annotations

import json
import os
import urllib.request
import urllib.parse


def sms_mode() -> str:
    return (os.environ.get("SMS_MODE") or "twilio").strip().lower()


def sms_configured() -> bool:
    mode = sms_mode()
    if mode == "twilio":
        return bool(
            os.environ.get("TWILIO_ACCOUNT_SID")
            and os.environ.get("TWILIO_AUTH_TOKEN")
            and os.environ.get("TWILIO_FROM")
        )
    if mode == "fast2sms":
        return bool(os.environ.get("FAST2SMS_API_KEY") and os.environ.get("FAST2SMS_SENDER_ID"))
    return False


def send_otp_sms(*, to_phone: str, otp: str) -> None:
    mode = sms_mode()
    if mode == "twilio":
        _send_twilio(to_phone=to_phone, otp=otp)
        return
    if mode == "fast2sms":
        _send_fast2sms(to_phone=to_phone, otp=otp)
        return
    raise RuntimeError(f"Unsupported SMS_MODE: {mode!r}")


def _send_twilio(*, to_phone: str, otp: str) -> None:
    from twilio.rest import Client  # type: ignore

    sid = os.environ.get("TWILIO_ACCOUNT_SID")
    token = os.environ.get("TWILIO_AUTH_TOKEN")
    from_phone = os.environ.get("TWILIO_FROM")
    if not sid or not token or not from_phone:
        raise RuntimeError("Twilio env not configured")

    client = Client(sid, token)
    client.messages.create(
        body=f"Your eVote OTP is {otp}. Valid for 5 minutes.",
        from_=from_phone,
        to=to_phone,
    )


def _send_fast2sms(*, to_phone: str, otp: str) -> None:
    """
    Basic Fast2SMS integration using their "quick transactional" style API.
    Uses environment variables:
      - FAST2SMS_API_KEY
      - FAST2SMS_SENDER_ID
      - FAST2SMS_ROUTE (default: q)
      - FAST2SMS_MESSAGE_TEMPLATE (default: "Your eVote OTP is {otp}. Valid for 5 minutes.")
    """
    api_key = os.environ.get("FAST2SMS_API_KEY")
    sender_id = os.environ.get("FAST2SMS_SENDER_ID")
    if not api_key or not sender_id:
        raise RuntimeError("Fast2SMS env not configured")

    route = os.environ.get("FAST2SMS_ROUTE", "q")
    template = os.environ.get("FAST2SMS_MESSAGE_TEMPLATE", "Your eVote OTP is {otp}. Valid for 5 minutes.")
    message = template.format(otp=otp)

    # Fast2SMS expects comma-separated numbers.
    numbers = to_phone.replace(" ", "")

    data = {
        "route": route,
        "sender_id": sender_id,
        "message": message,
        "numbers": numbers,
    }
    encoded = urllib.parse.urlencode(data).encode("utf-8")

    req = urllib.request.Request(
        "https://www.fast2sms.com/dev/bulkV2",
        data=encoded,
        headers={
            "authorization": api_key,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = resp.read().decode("utf-8", errors="replace")
        try:
            j = json.loads(payload)
        except json.JSONDecodeError:
            raise RuntimeError(f"Fast2SMS unexpected response: {payload[:200]}")
        if not bool(j.get("return", False)):
            raise RuntimeError(f"Fast2SMS send failed: {payload[:200]}")
