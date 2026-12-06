from django.contrib import admin
from django.http import HttpRequest
from .models import Source
from .models import QueryLog

@admin.register(Source)
class SourceAdmin(admin.ModelAdmin):
    list_display = ("title", "publisher", "category", "channel", "active", "last_ingested")
    list_filter = ("publisher", "category", "channel", "active")

@admin.register(QueryLog)
class QueryLogAdmin(admin.ModelAdmin):
    list_display = ("timestamp", "response_time_ms", "status_code")
    list_filter = ("status_code", "timestamp")
    date_hierarchy = "timestamp"
    readonly_fields = ("timestamp", "response_time_ms", "status_code")
    show_full_result_count = True

    def has_add_permission(self, request):
        return False
    def has_change_permission(self, request, obj=None):
        return False
    def has_delete_permission(self, request, obj=None):
        return False
