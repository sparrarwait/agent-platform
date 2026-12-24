"""The Mac's own web pages: the roadmap app, and the home and learning pages (B232, B240).

What each door answers is written here once. Envoy passes on nothing else, and neither does the
service behind it.
"""

ROADMAP_PORT = 8300
HOME_PORT = 8301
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
DOORS = {"roadmap": (ROADMAP_PORT, ROADMAP_ROUTES), "home": (HOME_PORT, HOME_ROUTES)}
