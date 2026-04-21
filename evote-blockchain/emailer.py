from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage


def smtp_configured() -> bool:
    return bool(os.environ.get("SMTP_HOST") and os.environ.get("SMTP_FROM"))


def send_otp_email(*, to_email: str, otp: str) -> None:
    """
    Sends OTP using SMTP settings from environment variables.

    Required:
      - SMTP_HOST
      - SMTP_FROM
    Optional:
      - SMTP_PORT (default 587)
      - SMTP_USERNAME
      - SMTP_PASSWORD
      - SMTP_TLS (default 1)
    """
    host = os.environ.get("SMTP_HOST")
    from_addr = os.environ.get("SMTP_FROM")
    if not host or not from_addr:
        raise RuntimeError("SMTP_HOST/SMTP_FROM not configured")

    port = int(os.environ.get("SMTP_PORT", "587"))
    username = os.environ.get("SMTP_USERNAME")
    password = os.environ.get("SMTP_PASSWORD")
    use_tls = os.environ.get("SMTP_TLS", "1") != "0"

    msg = EmailMessage()
    msg["Subject"] = "Your eVote OTP"
    msg["From"] = from_addr
    msg["To"] = to_email
    msg.set_content(
        "Your OTP is:\n\n"
        f"{otp}\n\n"
        "This OTP is valid for 5 minutes.\n"
    )

    with smtplib.SMTP(host, port, timeout=15) as s:
        if use_tls:
            s.starttls()
        if username and password:
            s.login(username, password)
        s.send_message(msg)
