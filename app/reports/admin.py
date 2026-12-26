from django.contrib import admin

from app.reports.models import Report


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ("network", "date_from", "date_to", "status", "expected_amount", "created_at")
    list_filter = ("status",)
    search_fields = ("network__name",)
