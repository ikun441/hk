"""Legacy configuration cannot re-enable a local AI demonstration path."""


def test_legacy_ai_mode_cannot_bypass_live_provider_consent(root, customer, message, monkeypatch):
    monkeypatch.setenv('AI_MODE', 'mock')
    monkeypatch.delenv('AI_API_KEY', raising=False)

    context = root.get('/api/ai/chat/context')
    assert context.status_code == 200, context.text
    assert context.json()['mode'] == 'real'

    response = root.post(f"/api/customers/{customer['id']}/analyze", json={})
    assert response.status_code == 409, response.text
    assert '真实 AI' in response.json()['detail']
