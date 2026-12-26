"""Regression guard for the Amplify preview's confirmed static asset defects."""
from pathlib import Path
import re

PUBLIC = Path(__file__).resolve().parents[1] / 'public'


def test_favicon_exists_at_browser_default_path():
    html = (PUBLIC / 'index.html').read_text()
    assert 'rel="icon" href="/favicon.ico"' in html
    assert (PUBLIC / 'favicon.ico').read_bytes()[:4] == b"\x00\x00\x01\x00"


def test_startup_no_longer_polls_optional_health_endpoint():
    html = (PUBLIC / 'index.html').read_text()
    assert 'warmBackendInBackground' not in html
    assert '/health?' not in html
    assert 'VOICE_AUTH_READY' in html
    assert 'initializeAuthenticatedFrontendOnce()' in html


def test_service_worker_only_names_existing_public_assets():
    sw = (PUBLIC / 'sw.js').read_text()
    for name in ('SHELL', 'EXTRAS'):
        assets = re.search(rf"const {name}=\[(.*?)\];", sw).group(1)
        for path in re.findall(r"'(/[^']+)'", assets):
            assert (PUBLIC / path.lstrip('/')).is_file(), path
