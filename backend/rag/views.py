import json
import logging

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from .forms import IngestionForm
from .guardrails import MAX_INPUT_CHARS, LimitReached
from .ingestion import ingest_upload
from .service import answer
from time import perf_counter
from .models import QueryLog

from django.contrib.admin.views.decorators import staff_member_required

logger = logging.getLogger(__name__)


@csrf_exempt   # fine for local dev; use proper CSRF/CORS handling when deploying
@require_POST
def ask(request):
    started = perf_counter()
    status_code = 500
    error_type = "unhandled_error"

    try:
        try:
            body = json.loads(request.body)
            q = body.get("question", "") if isinstance(body, dict) else ""
            q = q.strip() if isinstance(q, str) else ""
        except (json.JSONDecodeError, UnicodeDecodeError):
            status_code, error_type = 400, "invalid_json"
            return JsonResponse({"error": "Invalid JSON"}, status=status_code)
        
        if not q or len(q) > MAX_INPUT_CHARS:
            status_code, error_type = 400, "invalid_input"
            return JsonResponse({"error": "Please enter a shorter, non-empty message."}, status=status_code,)
        try:
            response = JsonResponse(answer(q, request.META.get("REMOTE_ADDR", "unknown")))
            status_code, error_type = response.status_code, ""
            return response
        except LimitReached as e:
            status_code, error_type = 429, "rate_limited"
            return JsonResponse({"error": str(e)}, status=status_code)
        except Exception as e:
            logger.exception("Chatbot answer generation failed")
            status_code, error_type = 502, type(e).__name__
            return JsonResponse({"error": "Could not generate an answer."}, status=status_code,)
    finally:
        elapsed_ms = (perf_counter() - started) * 1000
        try:
            QueryLog.objects.create(
                response_time_ms=round(elapsed_ms, 2),
                status_code=status_code,
                error_type=error_type[:100],
            )
        except Exception:
            logger.exception("Could not save query usage log")

@staff_member_required
def upload_source_view(request):
    result = error = None
    if request.method == "POST":
        form = IngestionForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                source = ingest_upload(form.cleaned_data)
                result = f"Saved '{source.title}' ({source.chunks.count()} chunks)."
            except ValueError as e:
                error = str(e)
    else:
        form = IngestionForm()
    return render(request, "chatbot/upload.html",
                  {"form": form, "result": result, "error": error})