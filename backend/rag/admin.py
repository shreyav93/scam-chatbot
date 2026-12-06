from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.template.response import TemplateResponse
from django.urls import path

from . import metrics
from .models import Source
from .models import QueryLog

@admin.register(Source)
class SourceAdmin(admin.ModelAdmin):
    list_display = ("title", "publisher", "category", "channel", "active", "last_ingested")
    list_filter = ("publisher", "category", "channel", "active")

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
