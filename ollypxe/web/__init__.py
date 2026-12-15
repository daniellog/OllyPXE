"""Web UI templates and asset management for OllyPXE."""

from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"

_INDEX_TEMPLATE = None
_LOGIN_TEMPLATE = None
_SETUP_TEMPLATE = None
_STYLE_CSS = None
_APP_JS = None


def get_style_css() -> str:
    global _STYLE_CSS
    if _STYLE_CSS is None:
        _STYLE_CSS = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    return _STYLE_CSS


def get_app_js() -> str:
    global _APP_JS
    if _APP_JS is None:
        _APP_JS = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    return _APP_JS


def render_login(message: str = "", oidc: bool = False) -> str:
    global _LOGIN_TEMPLATE
    if _LOGIN_TEMPLATE is None:
        _LOGIN_TEMPLATE = (TEMPLATES_DIR / "login.html").read_text(encoding="utf-8")
    sso = '<p style=text-align:center><a href=/oidc/login>Sign in with single sign-on</a></p>' if oidc else ""
    return _LOGIN_TEMPLATE.replace("{{ OIDC }}", sso).replace("{{ MESSAGE }}", message)


def render_setup(message: str = "") -> str:
    global _SETUP_TEMPLATE
    if _SETUP_TEMPLATE is None:
        _SETUP_TEMPLATE = (TEMPLATES_DIR / "setup.html").read_text(encoding="utf-8")
    return _SETUP_TEMPLATE.replace("{{ MESSAGE }}", message)


def render_index(rows_html: str, catalog_rows_html: str, driver_catalog_rows_html: str) -> str:
    global _INDEX_TEMPLATE
    if _INDEX_TEMPLATE is None:
        tpl = (TEMPLATES_DIR / "index.html").read_text(encoding="utf-8")
        tpl = tpl.replace("{{ STYLE }}", get_style_css())
        _INDEX_TEMPLATE = tpl
    return (
        _INDEX_TEMPLATE.replace("{{ ROWS }}", rows_html)
        .replace("{{ CATALOG_ROWS }}", catalog_rows_html)
        .replace("{{ DRIVER_CATALOG_ROWS }}", driver_catalog_rows_html)
    )
