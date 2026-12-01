import json
import logging
import os
import re

import requests
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)

MAX_SHARE_CHARS = 6000
SMS_MAX_CHARS = 1500
MAX_SENDS_PER_HOUR = 5
SUBJECT = "Senior ScamShield: please check this with me"
EMAIL_FOOTER = (
    "\n\n--\nThis was sent by someone using Senior ScamShield. "
    "If you do not know them, you can ignore this email."
)


def _rate_limited(ip):
    """Allow only a few sends per IP per hour so this cannot be used for spam."""
    key = f"share-count:{ip}"
    cache.add(key, 0, timeout=3600)
    try:
        count = cache.incr(key)
    except ValueError:  # key expired between add and incr
        cache.set(key, 1, timeout=3600)
        count = 1
    return count > MAX_SENDS_PER_HOUR


def _normalize_phone(raw):
    """Return +E.164 or None. Ten digits are treated as US numbers."""
    digits = re.sub(r"\D", "", raw)
    if raw.strip().startswith("+"):
        number = "+" + digits
    elif len(digits) == 10:
        number = "+1" + digits
    elif len(digits) == 11 and digits.startswith("1"):
        number = "+" + digits
    else:
        return None
    return number if re.fullmatch(r"\+\d{10,15}", number) else None


def _send_email(to, text):
    mail.send_mail(SUBJECT, text + EMAIL_FOOTER, None, [to])


def _send_sms(number, text):
    sid = os.environ.get("TWILIO_ACCOUNT_SID")
    token = os.environ.get("TWILIO_AUTH_TOKEN")
    sender = os.environ.get("TWILIO_FROM_NUMBER")
    body = text if len(text) <= SMS_MAX_CHARS else text[:SMS_MAX_CHARS].rstrip() + "…"
    resp = requests.post(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        auth=(sid, token),
        data={"From": sender, "To": number, "Body": body},
        timeout=10,
    )
    if resp.status_code >= 400:
        logger.error("Twilio rejected the message: %s %s", resp.status_code, resp.text)
        raise RuntimeError("SMS provider error")


@csrf_exempt  # same as /api/ask/: fine for local dev; tighten when deploying
@require_POST
def share_answer(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Invalid request."}, status=400)

    to = body.get("to")
    text = body.get("text")
    if not isinstance(to, str) or not isinstance(text, str):
        return JsonResponse({"error": "Invalid request."}, status=400)
    to, text = to.strip(), text.strip()
    if not to:
        return JsonResponse({"error": "Enter an email address or phone number."}, status=400)
    if not text or len(text) > MAX_SHARE_CHARS:
        return JsonResponse({"error": "There is nothing to send, or it is too long."}, status=400)

    is_email = "@" in to
    if is_email:
        try:
            validate_email(to)
        except ValidationError:
            return JsonResponse({"error": "That email address does not look right."}, status=400)
        target = to
    else:
        target = _normalize_phone(to)
        if not target:
            return JsonResponse(
                {"error": "That phone number does not look right. Include the area code."},
                status=400,
            )
        if not all(os.environ.get(k) for k in
                   ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER")):
            return JsonResponse(
                {"error": "Text messages are not set up on this server. Please use email."},
                status=501,
            )

    if _rate_limited(request.META.get("REMOTE_ADDR", "unknown")):
        return JsonResponse(
            {"error": "You have sent several answers already. Please try again in an hour."},
            status=429,
        )

    try:
        if is_email:
            _send_email(target, text)
        else:
            _send_sms(target, text)
    except Exception:
        logger.exception("Share send failed")
        return JsonResponse({"error": "Could not send it. Please try Copy instead."}, status=502)

    return JsonResponse({"message": "Email sent." if is_email else "Text message sent."})