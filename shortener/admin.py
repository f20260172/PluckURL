from django.contrib import admin
from .models import AbuseReport, ClickEvent, ShortLink


@admin.register(ShortLink)
class ShortLinkAdmin(admin.ModelAdmin):
    list_display = ("short_code", "long_url", "click_count", "is_custom", "is_archived", "is_flagged", "expires_at", "created_at")
    search_fields = ("short_code", "long_url")
    list_filter = ("is_custom", "is_archived", "is_flagged")


@admin.register(ClickEvent)
class ClickEventAdmin(admin.ModelAdmin):
    list_display = ("link", "clicked_at", "referrer", "device_type", "country")
    list_filter = ("device_type", "country")


@admin.register(AbuseReport)
class AbuseReportAdmin(admin.ModelAdmin):
    list_display = ("link", "reason", "status", "reporter_ip", "created_at")
    list_filter = ("reason", "status")
