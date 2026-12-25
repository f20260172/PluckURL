import json
from datetime import timedelta
from unittest.mock import patch

import jwt
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from shortener.models import AbuseReport, ClickEvent, ShortLink


@override_settings(RATE_LIMIT_MAX_REQUESTS=100, RATE_LIMIT_WINDOW_SECONDS=60, ALLOW_PRIVATE_IPS=False)
class PluckURLTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()

    def _post_json(self, url, payload, headers=None):
        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            **(headers or {}),
        )

    def _patch_json(self, url, payload, headers=None):
        return self.client.patch(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            **(headers or {}),
        )

    def test_end_to_end_create_redirect_and_analytics(self):
        res = self._post_json("/api/links/", {"long_url": "https://example.com/docs/intro"})
        self.assertEqual(res.status_code, 201)
        data = res.json()
        code = data["short_code"]
        self.assertGreaterEqual(len(code), 5)

        # Clear cache to verify read-through MISS -> HIT behavior
        cache.clear()
        redir1 = self.client.get(f"/{code}", HTTP_REFERER="https://google.com/search", HTTP_USER_AGENT="Mozilla/5.0 iPhone")
        self.assertEqual(redir1.status_code, 302)
        self.assertEqual(redir1["Location"], "https://example.com/docs/intro")
        self.assertEqual(redir1["X-Cache"], "MISS")

        # Second redirect -> cache HIT
        redir2 = self.client.get(f"/{code}")
        self.assertEqual(redir2.status_code, 302)
        self.assertEqual(redir2["X-Cache"], "HIT")

        link = ShortLink.objects.get(short_code=code)
        self.assertEqual(link.click_count, 2)
        self.assertEqual(ClickEvent.objects.filter(link=link).count(), 2)

        an = self.client.get(f"/api/links/{code}/analytics/")
        self.assertEqual(an.status_code, 200)
        an_data = an.json()
        self.assertEqual(an_data["total_clicks"], 2)
        self.assertEqual(len(an_data["sparkline"]), 7)
        self.assertTrue(any(r["referrer"] == "google.com" for r in an_data["referrers"]))
        self.assertTrue(any(d["device_type"] == "Mobile" for d in an_data["devices"]))

        # Dedicated analytics & popular pages render cleanly
        self.assertEqual(self.client.get("/analytics/").status_code, 200)
        self.assertEqual(self.client.get(f"/analytics/{code}/").status_code, 200)
        self.assertEqual(self.client.get("/popular/").status_code, 200)

    def test_custom_alias_validation_conflict_and_reserved_words(self):
        # Too short
        chk_short = self.client.get("/api/check-alias/?alias=abc")
        self.assertFalse(chk_short.json()["valid"])

        # Reserved word
        res_reserved = self._post_json("/api/links/", {"long_url": "https://example.com", "alias": "admin"})
        self.assertEqual(res_reserved.status_code, 400)

        # Valid alias
        res_ok = self._post_json("/api/links/", {"long_url": "https://example.com/a", "alias": "mathsfest"})
        self.assertEqual(res_ok.status_code, 201)

        # Availability check reports taken
        chk_taken = self.client.get("/api/check-alias/?alias=mathsfest")
        self.assertFalse(chk_taken.json()["available"])

        # Duplicate alias for different URL must fail with 409
        res_dup = self._post_json("/api/links/", {"long_url": "https://example.com/b", "alias": "mathsfest"})
        self.assertEqual(res_dup.status_code, 409)

    def test_expiry_and_click_cap(self):
        past = (timezone.now() - timedelta(hours=1)).isoformat()
        res_past = self._post_json("/api/links/", {"long_url": "https://example.com", "alias": "expired1", "expires_at": past})
        self.assertEqual(res_past.status_code, 400)

        # Create link with max_clicks=2
        res = self._post_json("/api/links/", {"long_url": "https://example.com/cap", "alias": "caplink1", "max_clicks": 2})
        self.assertEqual(res.status_code, 201)
        self.assertEqual(self.client.get("/caplink1").status_code, 302)
        self.assertEqual(self.client.get("/caplink1").status_code, 302)
        # 3rd click should be rejected
        self.assertEqual(self.client.get("/caplink1").status_code, 404)

    @override_settings(RATE_LIMIT_MAX_REQUESTS=3, RATE_LIMIT_WINDOW_SECONDS=60)
    def test_rate_limiting(self):
        cache.clear()
        for i in range(3):
            r = self._post_json("/api/links/", {"long_url": f"https://example.com/{i}"})
            self.assertEqual(r.status_code, 201)
        r4 = self._post_json("/api/links/", {"long_url": "https://example.com/4"})
        self.assertEqual(r4.status_code, 429)

    def test_abuse_protection_ssrf_and_self_redirect(self):
        for bad_url in [
            "javascript:alert(1)",
            "http://127.0.0.1:8000/secret",
            "http://10.0.0.5/internal",
            "http://localhost/admin",
            "https://pluckurl.com/mathsfest",
        ]:
            res = self._post_json("/api/links/", {"long_url": bad_url})
            self.assertEqual(res.status_code, 400, f"Expected 400 for {bad_url}")

    def test_report_abuse_auto_quarantine(self):
        res = self._post_json("/api/links/", {"long_url": "https://example.com/sus", "alias": "suslink1"})
        self.assertEqual(res.status_code, 201)
        # Warm cache
        self.assertEqual(self.client.get("/suslink1").status_code, 302)
        for _ in range(3):
            rep = self._post_json("/api/report/", {"short_code": "suslink1", "reason": "phishing"})
            self.assertEqual(rep.status_code, 200)
        self.assertEqual(AbuseReport.objects.filter(link__short_code="suslink1").count(), 3)
        # Quarantine invalidates cache and blocks redirect
        self.assertEqual(self.client.get("/suslink1").status_code, 404)

    def test_edit_archive_delete_ownership_and_cache_invalidation(self):
        owner1 = {"HTTP_X_OWNER_TOKEN": "owner-alpha"}
        owner2 = {"HTTP_X_OWNER_TOKEN": "owner-beta"}
        res = self._post_json("/api/links/", {"long_url": "https://example.com/v1", "alias": "editme1"}, headers=owner1)
        self.assertEqual(res.status_code, 201)

        # Warm cache
        self.assertEqual(self.client.get("/editme1")["Location"], "https://example.com/v1")

        # Non-owner cannot edit or delete
        self.assertEqual(self._patch_json("/api/links/editme1/", {"long_url": "https://example.com/hack"}, headers=owner2).status_code, 403)
        self.assertEqual(self.client.delete("/api/links/editme1/", **owner2).status_code, 403)

        # Owner edits URL -> cache invalidated
        upd = self._patch_json("/api/links/editme1/", {"long_url": "https://example.com/v2"}, headers=owner1)
        self.assertEqual(upd.status_code, 200)
        redir = self.client.get("/editme1")
        self.assertEqual(redir["X-Cache"], "MISS")
        self.assertEqual(redir["Location"], "https://example.com/v2")

        # Archive blocks redirect
        self._patch_json("/api/links/editme1/", {"is_archived": True}, headers=owner1)
        self.assertEqual(self.client.get("/editme1").status_code, 404)

        # Delete removes link
        self.assertEqual(self.client.delete("/api/links/editme1/", **owner1).status_code, 200)
        self.assertFalse(ShortLink.objects.filter(short_code="editme1").exists())

    @patch("shortener.services.requests.get")
    def test_unfurl_preview(self, mock_get):
        class FakeResp:
            status_code = 200
            class raw:
                @staticmethod
                def read(*args, **kwargs):
                    return b"<html><head><title>Example Domain</title></head></html>"
        mock_get.return_value = FakeResp()
        res = self._post_json("/api/unfurl/", {"url": "https://example.com"})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["safe"])
        self.assertEqual(res.json()["title"], "Example Domain")

    @override_settings(SUPABASE_JWT_SECRET="test-supabase-jwt-secret-key-at-least-32-bytes")
    def test_supabase_jwt_ownership(self):
        secret = "test-supabase-jwt-secret-key-at-least-32-bytes"
        tok_u1 = jwt.encode({"sub": "user-uuid-1", "aud": "authenticated"}, secret, algorithm="HS256")
        tok_u2 = jwt.encode({"sub": "user-uuid-2", "aud": "authenticated"}, secret, algorithm="HS256")

        res = self._post_json(
            "/api/links/",
            {"long_url": "https://example.com/sb1", "alias": "supalink1"},
            headers={"HTTP_AUTHORIZATION": f"Bearer {tok_u1}"},
        )
        self.assertEqual(res.status_code, 201)

        # Different Supabase user cannot edit
        res_forbid = self._patch_json(
            "/api/links/supalink1/",
            {"long_url": "https://example.com/hijack"},
            headers={"HTTP_AUTHORIZATION": f"Bearer {tok_u2}"},
        )
        self.assertEqual(res_forbid.status_code, 403)

        # Same Supabase user can edit
        res_ok = self._patch_json(
            "/api/links/supalink1/",
            {"long_url": "https://example.com/sb2"},
            headers={"HTTP_AUTHORIZATION": f"Bearer {tok_u1}"},
        )
        self.assertEqual(res_ok.status_code, 200)
