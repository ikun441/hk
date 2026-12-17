import os

import pytest

from app.models import Audit
from app.services import ai_service


@pytest.fixture(autouse=True)
def isolate_runtime_ai_settings(tmp_path):
    """Keep runtime-setting tests from changing the process or project .env."""
    original_root = ai_service.ROOT
    baseline = {
        'AI_MODEL': 'deepseek-chat',
        'AI_BASE_URL': 'https://api.deepseek.com/v1',
    }
    ai_service.ROOT = tmp_path / 'runtime'
    ai_service.ROOT.mkdir()
    os.environ.pop('AI_MODE', None)
    for key, value in baseline.items():
        os.environ[key] = value
    os.environ.pop('AI_API_KEY', None)
    try:
        yield
    finally:
        ai_service.ROOT = original_root
        os.environ.pop('AI_MODE', None)
        for key, value in baseline.items():
            os.environ[key] = value
        os.environ.pop('AI_API_KEY', None)


def test_ai_settings_save_key_without_restart_or_disclosure(root, env, tmp_path, monkeypatch):
    env_path = tmp_path / 'runtime' / '.env'
    env_path.parent.mkdir(exist_ok=True)
    env_path.write_text('HOST=127.0.0.1\nOTHER_SETTING=kept\n', encoding='utf-8')
    monkeypatch.setattr(ai_service, 'ROOT', env_path.parent)
    payload = {
        'company_name': '企客测试',
        'external_ai_enabled': True,
        'data_policy': '仅发送已获授权并脱敏的数据。',
        'ai_model': 'local-chat',
        'ai_base_url': 'http://127.0.0.1:1234/v1',
        'ai_api_key': 'local-secret-value',
        'clear_ai_api_key': False,
    }

    saved = root.put('/api/admin/settings', json=payload)

    assert saved.status_code == 200, saved.text
    assert os.environ['AI_MODEL'] == 'local-chat'
    assert os.environ['AI_BASE_URL'] == 'http://127.0.0.1:1234/v1'
    assert os.environ['AI_API_KEY'] == 'local-secret-value'
    status = root.get('/api/admin/settings').json()['ai']
    assert status['mode'] == 'real'
    assert status['configured'] is True
    assert status['model'] == 'local-chat'
    assert status['base_url'] == 'http://127.0.0.1:1234/v1'
    assert 'local-secret-value' not in saved.text + str(status)
    assert 'local-secret-value' in env_path.read_text(encoding='utf-8')
    assert 'HOST=127.0.0.1' in env_path.read_text(encoding='utf-8')
    assert 'OTHER_SETTING=kept' in env_path.read_text(encoding='utf-8')
    assert env_path.stat().st_mode & 0o777 == 0o600
    with env[1]() as db:
        record = db.query(Audit).filter_by(action='settings.update').one()
        assert 'local-secret-value' not in str(record.detail)
        assert record.detail['ai_api_key_updated'] is True


def test_ai_runtime_settings_preserve_and_clear_key(root, tmp_path, monkeypatch):
    env_path = tmp_path / 'runtime' / '.env'
    env_path.parent.mkdir(exist_ok=True)
    monkeypatch.setattr(ai_service, 'ROOT', env_path.parent)
    monkeypatch.setenv('AI_API_KEY', 'existing-secret')
    base = {'company_name': '企客', 'external_ai_enabled': False, 'data_policy': ''}

    preserved = root.put('/api/admin/settings', json=base | {
        'ai_model': 'model-a',
        'ai_base_url': 'https://ai.example.test/v1', 'ai_api_key': None,
    })
    assert preserved.status_code == 200, preserved.text
    assert os.environ['AI_API_KEY'] == 'existing-secret'
    assert 'AI_API_KEY' not in env_path.read_text(encoding='utf-8')

    cleared = root.put('/api/admin/settings', json=base | {
        'ai_model': 'model-a',
        'ai_base_url': 'https://ai.example.test/v1', 'clear_ai_api_key': True,
    })
    assert cleared.status_code == 200, cleared.text
    assert 'AI_API_KEY' not in os.environ
    assert 'AI_API_KEY' not in env_path.read_text(encoding='utf-8')


@pytest.mark.parametrize('url', [
    'http://8.8.8.8/v1',
    'http://ai.example.test/v1',
    'https://user:password@ai.example.test/v1',
    'https://ai.example.test/v1?token=secret',
])
def test_ai_settings_reject_unsafe_urls(root, url):
    response = root.put('/api/admin/settings', json={
        'company_name': '企客', 'external_ai_enabled': False, 'data_policy': '',
        'ai_model': 'model-a', 'ai_base_url': url,
    })
    assert response.status_code == 422


def test_ai_settings_accept_ipv4_and_ipv6_loopback(root):
    base = {'company_name': '企客', 'external_ai_enabled': False, 'data_policy': '',
            'ai_model': 'model-a'}
    for url in ('http://127.0.0.1:1234/v1', 'http://[::1]:1234/v1', 'http://localhost:1234/v1'):
        response = root.put('/api/admin/settings', json=base | {'ai_base_url': url})
        assert response.status_code == 200, response.text


def test_only_superadmin_can_change_runtime_ai_config(env, monkeypatch, tmp_path):
    monkeypatch.setattr(ai_service, 'ROOT', tmp_path)
    client = env[0]('manager')
    response = client.put('/api/admin/settings', json={
        'company_name': '企客', 'external_ai_enabled': False, 'data_policy': '',
        'ai_model': 'model-a',
        'ai_base_url': 'https://ai.example.test/v1', 'ai_api_key': 'must-not-save',
    })
    assert response.status_code == 403
    assert not (tmp_path / '.env').exists()
