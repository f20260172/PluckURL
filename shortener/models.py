from django.db import models
from django.utils import timezone


class ShortLink(models.Model):
    short_code = models.SlugField(max_length=64, unique=True, db_index=True)
    long_url = models.URLField(max_length=2048)
    domain = models.CharField(max_length=128, default="pluckurl.com")
    is_custom = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    max_clicks = models.PositiveIntegerField(null=True, blank=True)
    click_count = models.PositiveBigIntegerField(default=0)
    is_archived = models.BooleanField(default=False)
    is_flagged = models.BooleanField(default=False)
    owner_token = models.CharField(max_length=64, db_index=True, blank=True)
    supabase_user_id = models.CharField(max_length=64, db_index=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_clicked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["-created_at"]),
            models.Index(fields=["-click_count"]),
        ]

    def __str__(self) -> str:
        return f"{self.short_code} -> {self.long_url}"

    def is_expired(self) -> bool:
        if self.expires_at and timezone.now() >= self.expires_at:
            return True
        if self.max_clicks is not None and self.click_count >= self.max_clicks:
            return True
        return False

    def is_active(self) -> bool:
        return not self.is_archived and not self.is_flagged and not self.is_expired()


class ClickEvent(models.Model):
    link = models.ForeignKey(ShortLink, on_delete=models.CASCADE, related_name="clicks")
    clicked_at = models.DateTimeField(auto_now_add=True, db_index=True)
    referrer = models.CharField(max_length=255, default="Direct")
    device_type = models.CharField(max_length=32, default="Desktop")
    country = models.CharField(max_length=64, default="Unknown")

    class Meta:
        ordering = ["-clicked_at"]
        indexes = [
            models.Index(fields=["link", "clicked_at"]),
        ]


class AbuseReport(models.Model):
    REASON_CHOICES = [
        ("phishing", "Phishing / Credential Harvesting"),
        ("malware", "Malware / Harmful Download"),
        ("spam", "Spam / Misleading Redirect"),
        ("harassment", "Abuse or Illegal Content"),
        ("other", "Other"),
    ]
    link = models.ForeignKey(ShortLink, on_delete=models.CASCADE, related_name="reports")
    reason = models.CharField(max_length=32, choices=REASON_CHOICES, default="other")
    details = models.TextField(blank=True)
    reporter_ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=32, default="pending")

    class Meta:
        ordering = ["-created_at"]
