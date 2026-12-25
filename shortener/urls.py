from django.urls import path
from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("popular/", views.popular_dashboard, name="popular_dashboard"),
    path("analytics/", views.analytics_page, name="analytics_page"),
    path("analytics/<slug:short_code>/", views.analytics_page, name="analytics_detail"),
    path("api/health/", views.api_health, name="api_health"),
    path("api/check-alias/", views.api_check_alias, name="api_check_alias"),
    path("api/links/", views.api_links_collection, name="api_links_collection"),
    path("api/links/<slug:short_code>/", views.api_link_detail, name="api_link_detail"),
    path("api/links/<slug:short_code>/analytics/", views.api_link_analytics, name="api_link_analytics"),
    path("api/unfurl/", views.api_unfurl_preview, name="api_unfurl_preview"),
    path("api/report/", views.api_report_abuse, name="api_report_abuse"),
    path("<slug:short_code>/", views.redirect_short_url, name="redirect_short_url_slash"),
    path("<slug:short_code>", views.redirect_short_url, name="redirect_short_url"),
]
