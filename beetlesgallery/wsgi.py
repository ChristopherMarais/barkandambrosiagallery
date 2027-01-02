"""
WSGI config for beetlesgallery project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.0/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application
from django.urls import get_resolver

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'beetlesgallery.settings')

application = get_wsgi_application()

# Django loads the pages' code when the first request comes, and that visitor waits for some seconds. gunicorn starts a
# new process after about every 2,000 requests (docker-compose.prod.yml), so it is loaded here: a process takes its
# first visitor when it is ready, and the others go on serving until then.
get_resolver().url_patterns
