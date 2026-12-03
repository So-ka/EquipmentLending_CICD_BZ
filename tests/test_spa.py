"""Static SPA checks. No browser required; the E2E smoke test covers HTTP."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = ROOT / "gateway" / "html"


def test_shell_and_assets_exist():
    index = (HTML / "index.html").read_text(encoding="utf-8")
    assert 'id="app"' in index
    assert 'id="toast-stack"' in index
    assert 'id="confirm-dialog"' in index
    assert "/assets/app.js" in index
    assert "/assets/app.css" in index
    for asset in ("app.js", "app.css", "api.js", "icons.js", "ui.js"):
        assert (HTML / "assets" / asset).is_file(), asset


def test_no_server_side_template_syntax_leaks():
    for path in HTML.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        assert "{{" not in text and "{%" not in text, path


def test_spa_imports_resolve():
    app_js = (HTML / "assets" / "app.js").read_text(encoding="utf-8")
    for module in ("./api.js", "./icons.js", "./ui.js"):
        assert f'from "{module}"' in app_js
        assert (HTML / "assets" / module[2:]).is_file()


def test_public_api_base_is_relative():
    api_js = (HTML / "assets" / "api.js").read_text(encoding="utf-8")
    assert 'const BASE = "/api/v1"' in api_js
    assert "http://" not in api_js


def test_navigation_targets_hash_routes():
    index = (HTML / "index.html").read_text(encoding="utf-8")
    assert 'href="#/equipment"' in index
    assert 'href="#/loans"' in index


def test_assets_are_referenced_by_the_shell():
    index = (HTML / "index.html").read_text(encoding="utf-8")
    referenced = set(re.findall(r'(?:src|href)="(/assets/[^"]+)"', index))
    assert referenced
    for ref in referenced:
        assert (HTML / ref.lstrip("/")).is_file(), ref
