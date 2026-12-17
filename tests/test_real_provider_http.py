import json

import httpx as httpx_module
from httpx import Client as REAL_HTTPX_CLIENT

from app.services import ai_service, chat_service


def test_live_http_provider_and_key_hot_update(root, customer, monkeypatch, tmp_path):
    calls = []
    def handler(request):
        body = json.loads(request.content)
        calls.append({
            'path': request.url.path, 'authorization': request.headers.get('Authorization'),
            'model': body.get('model'), 'messages': body.get('messages', []),
        })
        system = body['messages'][0]['content']
        if 'CRM 只读查询规划器' in system:
            content = json.dumps({'queries': [{
                'resource': 'customer_detail', 'query': '', 'customer_id': None,
                'status': '', 'followup_due': False, 'limit': 10,
            }]}, ensure_ascii=False)
        else:
            content = '已根据当前授权范围查询。'
        return httpx_module.Response(200, json={'choices': [{
            'message': {'content': content}, 'finish_reason': 'stop'}]})

    def provider_client(*args, **kwargs):
        return REAL_HTTPX_CLIENT(transport=httpx_module.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx_module, 'Client', provider_client)
    monkeypatch.setattr(ai_service, 'ROOT', tmp_path)
    try:
        base = 'http://127.0.0.1:1234/v1'
        settings = {
            'company_name': '测试 CRM', 'external_ai_enabled': True,
            'data_policy': '仅使用本地合成测试数据。', 'ai_model': 'local-model',
            'ai_base_url': base, 'ai_api_key': 'first-runtime-key',
        }
        saved = root.put('/api/admin/settings', json=settings)
        assert saved.status_code == 200, saved.text
        first = root.post('/api/ai/chat', json={
            'message': '查询客户档案', 'customer_id': customer['id'],
            'external_consent': True,
        })
        assert first.status_code == 200, first.text
        assert first.json()['answer']
        assert [call['authorization'] for call in calls] == [
            'Bearer first-runtime-key', 'Bearer first-runtime-key']
        assert all(call['model'] == 'local-model' for call in calls)
        assert all(call['path'] == '/v1/chat/completions' for call in calls)
        assert customer['name'] not in json.dumps(calls, ensure_ascii=False)

        updated = root.put('/api/admin/settings', json=settings | {'ai_api_key': 'second-runtime-key'})
        assert updated.status_code == 200, updated.text
        before = len(calls)
        second = root.post('/api/ai/chat', json={
            'message': '查询客户档案', 'customer_id': customer['id'],
            'external_consent': True,
        })
        assert second.status_code == 200, second.text
        assert [call['authorization'] for call in calls[before:]] == [
            'Bearer second-runtime-key', 'Bearer second-runtime-key']
    finally:
        pass
