"""The Mac's own web pages: the roadmap app, the home and learning pages, the digest and the mail page
(B232, B240, B241, B347).

What each door answers is written here once. Envoy passes on nothing else, and neither does the
service behind it.
"""

import re

ROADMAP_PORT = 8300
HOME_PORT = 8301
DIGEST_PORT = 8302
MAIL_PORT = 8303
FRONT_DOOR_PORT = 8310  # the one sign-in (B365)
APP_PORT = 8304  # the one app (B380). Reached only through the sign-in: it has no address of its own
APP_ADDRESS = re.compile(r"[a-z0-9][a-z0-9-]*\.[a-z0-9-]+\.ts\.net")  # the Mac's Tailscale name
ROADMAP_ROUTES = (
    ("GET", "/"),
    ("GET", "/roadmap.js"),
    ("GET", "/roadmap.css"),
    ("GET", "/api/roadmap"),
    ("POST", "/api/sign-in"),
    ("POST", "/api/sign-out"),
    ("POST", "/api/change"),
)
HOME_ROUTES = (("GET", "/"), ("GET", "/learning"))
APP_ROUTES = (
    ("GET", "/"),
    ("GET", "/app.js"),
    ("GET", "/app.css"),
    ("GET", "/nav.css"),
    ("GET", "/api/today"),
    ("GET", "/areas.js"),
    ("GET", "/api/areas"),
    ("POST", "/api/suggestion"),
    ("GET", "/chat.js"),
    ("GET", "/chat.css"),
    ("GET", "/api/chat"),
    ("POST", "/api/chat"),
    ("POST", "/api/chat-file"),
    # The pages that have addresses of their own on the Mac, inside the app's frame.
    ("GET", "/roadmap"),
    ("GET", "/roadmap.js"),
    ("GET", "/roadmap.css"),
    ("GET", "/api/roadmap"),
    ("POST", "/api/change"),
    ("GET", "/digest"),
    ("GET", "/digest.js"),
    ("GET", "/style.css"),
    ("GET", "/api/digest"),
    ("POST", "/api/rate"),
    ("GET", "/loops"),
    ("GET", "/loops.js"),
    ("GET", "/api/loops"),
    ("GET", "/reports"),
    ("GET", "/reports.js"),
    ("GET", "/api/reports"),
    ("GET", "/maps"),
    ("GET", "/maps.js"),
    ("GET", "/field-map.html"),
    ("GET", "/model-map.html"),
    ("GET", "/mail"),
    ("GET", "/mail.js"),
    ("GET", "/api/mail"),
    ("POST", "/api/decide"),
    ("GET", "/learning"),
    ("GET", "/marks.js"),
    ("GET", "/api/marks"),
    ("POST", "/api/marks"),
)
DIGEST_ROUTES = (
    ("GET", "/"),
    ("GET", "/digest.js"),
    ("GET", "/style.css"),
    ("GET", "/api/digest"),
    ("POST", "/api/sign-in"),
    ("POST", "/api/sign-out"),
    ("POST", "/api/rate"),
)
MAIL_ROUTES = (
    ("GET", "/"),
    ("GET", "/mail.js"),
    ("GET", "/style.css"),
    ("GET", "/api/mail"),
    ("POST", "/api/sign-in"),
    ("POST", "/api/sign-out"),
    ("POST", "/api/decide"),
)
DOORS = {"roadmap": (ROADMAP_PORT, ROADMAP_ROUTES), "home": (HOME_PORT, HOME_ROUTES), "digest": (DIGEST_PORT, DIGEST_ROUTES),
         "mail": (MAIL_PORT, MAIL_ROUTES)}
