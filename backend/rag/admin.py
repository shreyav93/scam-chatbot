from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path

from . import ingestion, metrics
from .models import Chunk, Source
from .models import QueryLog

@admin.register(Source)
class SourceAdmin(admin.ModelAdmin):
    change_list_template = "admin/rag/source/change_list.html"
    list_display = ("title", "publisher", "category", "channel", "active", "last_ingested")
    list_filter = ("publisher", "category", "channel", "active")

    def get_urls(self):
        return [
            path(
                "reingest/",
                self.admin_site.admin_view(self.reingest_view),
                name="rag_source_reingest",
            ),
            path(
                "clear/",
                self.admin_site.admin_view(self.clear_view),
                name="rag_source_clear",
            ),
            *super().get_urls(),
        ]

    def _check_kb_permission(self, request):
        if not (self.has_change_permission(request) and self.has_delete_permission(request)):
            raise PermissionDenied

    def _confirm_page(self, request, action, title):
        sources = ingestion.refetchable_sources()
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": title,
            "action": action,
            "sources": sources.order_by("title"),
            "chunk_count": Chunk.objects.filter(source__in=sources).count(),
            "upload_count": Source.objects.filter(url__startswith=ingestion.UPLOAD_URL_PREFIX).count(),
        }
        return TemplateResponse(request, "admin/rag/source/kb_confirm.html", context)

    def clear_view(self, request: HttpRequest):
        self._check_kb_permission(request)

        if request.method == "POST" and request.POST.get("confirm") == "yes":
            cleared = ingestion.clear_knowledge_base()
            self.message_user(
                request,
                f"Cleared {cleared} chunks. The chatbot has no web sources to answer from "
                "until you re-ingest.",
                messages.SUCCESS,
            )
            return redirect("admin:rag_source_changelist")

        return self._confirm_page(request, "clear", "Clear knowledge base")

    def reingest_view(self, request: HttpRequest):
        self._check_kb_permission(request)

        if request.method == "POST" and request.POST.get("confirm") == "yes":
            try:
                result = ingestion.rebuild_knowledge_base()
            except Exception as e:
                self.message_user(
                    request,
                    f"Re-ingestion failed, so the existing knowledge base was kept: {e}",
                    messages.ERROR,
                )
                return redirect("admin:rag_source_changelist")

            self.message_user(
                request,
                f"Cleared {result['chunks_cleared']} chunks and re-ingested "
                f"{len(result['ingested'])} sources ({result['chunks_created']} new chunks).",
                messages.SUCCESS,
            )
            for line in result["failed"]:
                self.message_user(request, f"Not re-ingested, now has no content: {line}", messages.WARNING)
            return redirect("admin:rag_source_changelist")

        return self._confirm_page(request, "reingest", "Clear and re-ingest knowledge base")

@admin.register(QueryLog)
class QueryLogAdmin(admin.ModelAdmin):
    RANGES = (1, 7, 30, 90)
    DEFAULT_RANGE = 30

    change_list_template = "admin/rag/querylog/change_list.html"
    list_display = ("timestamp", "response_time_ms", "status_code", "error_type", "succeeded")
    list_filter = ("status_code", "error_type", "timestamp")
    date_hierarchy = "timestamp"
    readonly_fields = ("timestamp", "response_time_ms", "status_code", "error_type")
    show_full_result_count = True

    def has_add_permission(self, request):
        return False
    def has_change_permission(self, request, obj=None):
        return False
    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(boolean=True, description="Succeeded")
    def succeeded(self, obj):
        return not obj.is_failure

    def get_urls(self):
        return [
            path(
                "performance/",
                self.admin_site.admin_view(self.performance_view),
                name="rag_querylog_performance",
            ),
            *super().get_urls(),
        ]

    def performance_view(self, request: HttpRequest):
        if not self.has_view_permission(request):
            raise PermissionDenied

        try:
            days = int(request.GET.get("days", self.DEFAULT_RANGE))
        except ValueError:
            days = self.DEFAULT_RANGE
        if days not in self.RANGES:
            days = self.DEFAULT_RANGE

        logs, start_date = metrics.window(days)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Chatbot performance",
            "days": days,
            "ranges": self.RANGES,
            "start_date": start_date,
            "summary": metrics.summarize(logs),
            "all_time": metrics.summarize(QueryLog.objects.all()),
            "history": metrics.daily_history(logs, start_date),
            "failures": metrics.failure_breakdown(logs),
        }
        return TemplateResponse(request, "admin/rag/querylog/performance.html", context)
