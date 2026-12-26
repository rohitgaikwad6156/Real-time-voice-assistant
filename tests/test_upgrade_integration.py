"""Regression safety checks for the integrated voice assistant release."""
from pathlib import Path

from fastapi.testclient import TestClient


def test_token_per_login_is_distinct(monkeypatch):
    from app.services.auth import create_access_token, decode_access_token
    monkeypatch.setenv('JWT_SECRET', 'a-long-test-only-secret-which-will-never-be-used-in-production')
    first = create_access_token('test-owner', 'test@example.test')
    second = create_access_token('test-owner', 'test@example.test')
    assert first != second
    assert decode_access_token(first)['sub'] == 'test-owner'
    assert decode_access_token(first)['jti'] != decode_access_token(second)['jti']


def test_legacy_audio_is_owner_scoped(tmp_path, monkeypatch):
    from app.main import app, current_user, retain_owned_audio
    monkeypatch.chdir(tmp_path)
    raw = Path('raw.mp3')
    raw.write_bytes(b'synthetic test bytes')
    owned = retain_owned_audio(raw, 'owner-1')
    assert not raw.exists()
    client = TestClient(app)
    try:
        app.dependency_overrides[current_user] = lambda: {'id': 'owner-2'}
        assert client.get(f'/api/audio/{owned.name}').status_code == 404
        app.dependency_overrides[current_user] = lambda: {'id': 'owner-1'}
        assert client.get(f'/api/audio/{owned.name}').content == b'synthetic test bytes'
    finally:
        app.dependency_overrides.pop(current_user, None)


def test_readiness_does_not_claim_connected_database(monkeypatch):
    from app.main import app
    monkeypatch.setattr('app.main.database_status', lambda: {'configured': True, 'connected': False})
    resp = TestClient(app).get('/ready')
    assert resp.status_code == 503
    assert resp.json()['status'] == 'degraded'


def test_cors_allows_owned_resource_updates():
    from app.main import app
    resp = TestClient(app).options('/api/notes/example', headers={
        'Origin': 'http://localhost:8000', 'Access-Control-Request-Method': 'PATCH',
        'Access-Control-Request-Headers': 'Authorization, Content-Type',
    })
    assert resp.status_code == 200
    assert 'PATCH' in resp.headers['access-control-allow-methods']


def test_integrated_auth_and_all_feature_routers(monkeypatch, tmp_path):
    import mongomock
    from app.database import mongodb
    from app.main import app
    from app.tools.registry import get_default_registry
    from app.routers.platform import init_indexes
    monkeypatch.setenv('JWT_SECRET', 'integration-fixture-only-secret-not-used-in-production')
    monkeypatch.setenv('GOOGLE_CLIENT_ID', '')
    monkeypatch.setenv('VOICE_SHARED_RATE_LIMITS', 'false')
    db = mongomock.MongoClient().combined_test
    db.users.create_index('email', unique=True)
    monkeypatch.setattr(mongodb, '_db', db)
    init_indexes(db)
    client = TestClient(app)
    def register(prefix):
        response=client.post('/api/auth/register',json={'name':prefix,'email':prefix+'@example.com','password':'fixture-password!123'})
        assert response.status_code==200,response.text
        return {'Authorization':'Bearer '+response.json()['access_token']},response.json()['conversation_id']
    a, cid=register('fixture-a'); b, _=register('fixture-b')
    for path in ('/api/personal/settings','/api/knowledge/documents','/api/actions','/api/platform/devices','/api/usage'):
        assert client.get(path,headers=a).status_code==200,path
        assert client.get(path).status_code==401,path
    note=client.post('/api/personal/notes',headers=a,json={'title':'DSA','content':'Test note'}).json()['note']
    assert client.get('/api/personal/notes/'+note['id'],headers=b).status_code==404
    doc=client.post('/api/knowledge/documents',headers=a,files={'file':('notes.txt',b'Binary search uses sorted collections.')})
    assert doc.status_code==201,doc.text
    assert client.get('/api/knowledge/documents',headers=b).json()['documents']==[]
    assert client.delete('/api/conversations/'+cid,headers=b).status_code==404
    assert len(get_default_registry().list_tools())>=18
    assert client.delete('/api/platform/devices/current',headers=a).status_code==200
    assert client.get('/api/auth/me',headers=a).status_code==401
    assert client.get('/api/auth/me',headers=b).status_code==200
