"""WSGI config for PluckURL (supports Gunicorn and Vercel)."""
import os
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "pluckurl_project.settings")

application = get_wsgi_application()
app = application
