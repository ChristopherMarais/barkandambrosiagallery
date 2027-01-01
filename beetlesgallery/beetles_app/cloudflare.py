"""
What Cloudflare tells us about a visitor (docs/cloudflare_tunnel.md).

Django compares the address that a form comes from with the address of the site, https included, so it has to know how the visitor got
here. X-Forwarded-Proto says it (settings.SECURE_PROXY_SSL_HEADER), but for a site behind a Cloudflare Tunnel it was seen to say "http"
for a visitor with https, and then every form is refused. CF-Visitor always has the visitor's own way.

Cloudflare writes these headers itself, and nobody else reaches the site (scripts/prod_firewall.sh): a visitor cannot make them up.
"""


class VisitorsSchemeMiddleware:
    """Before everything else: who uses https does so for Django too."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if '"https"' in request.META.get("HTTP_CF_VISITOR", ""):   # {"scheme":"https"}
            request.META["HTTP_X_FORWARDED_PROTO"] = "https"
        return self.get_response(request)
