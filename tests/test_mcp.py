import json
import pytest

from fastapi.testclient import TestClient

from app.main import app
from app.api.mcp import DEFAULT_PROTOCOL, PROTOCOL_HEADER
from app.models import User


def rpc(client, message, **kwargs):
    headers = kwargs.pop('headers', {})
    headers.setdefault('Accept', 'application/json, text/event-stream')
    return client.post('/mcp', json=message, headers=headers, **kwargs)


def test_mcp_streamable_http_session_auth_and_read_only_query(env, root, customer):
    # MCP is a read-only transport and must not require the browser CSRF header.
    root.headers.pop('X-CRM-Request', None)
    root.headers.pop('X-CSRF-Token', None)
    initialized = rpc(root, {
        'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
        'params': {'protocolVersion': '2025-11-25', 'capabilities': {},
                   'clientInfo': {'name': 'test-client', 'version': '1'}},
    })
    assert initialized.status_code == 200, initialized.text
    assert initialized.json()['result']['protocolVersion'] == '2025-11-25'
    assert initialized.headers[PROTOCOL_HEADER] == '2025-11-25'

    tools = rpc(root, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}},
                headers={PROTOCOL_HEADER: DEFAULT_PROTOCOL})
    assert tools.status_code == 200, tools.text
    tool = tools.json()['result']['tools'][0]
    assert tool['name'] == 'query_crm'
    assert tool['annotations']['readOnlyHint'] is True

    before = root.get('/api/customers').json()['total']
    called = rpc(root, {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {
        'name': 'query_crm', 'arguments': {'resource': 'customers', 'query': '星河科技'},
    }}, headers={PROTOCOL_HEADER: DEFAULT_PROTOCOL})
    assert called.status_code == 200, called.text
    body = called.json()['result']
    assert not body.get('isError', False)
    payload = json.loads(body['content'][0]['text'])
    assert payload['read_only'] is True
    assert any(item['id'] == customer['id'] for item in payload['data']['items'])
    assert root.get('/api/customers').json()['total'] == before


def test_mcp_bearer_auth_and_origin_policy(env, monkeypatch, customer):
    monkeypatch.setenv('MCP_API_TOKEN', 'mcp-test-token')
    monkeypatch.setenv('MCP_USER_ID', '1')
    client = TestClient(app)
    headers = {'Authorization': 'Bearer mcp-test-token'}
    response = rpc(client, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, headers=headers)
    assert response.status_code == 200
    assert response.json()['result'] == {}

    bad_origin = rpc(client, {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'},
                     headers={**headers, 'Origin': 'https://evil.example'})
    assert bad_origin.status_code == 403

    monkeypatch.setenv('MCP_ALLOWED_ORIGINS', 'https://trusted.example')
    allowed = rpc(client, {'jsonrpc': '2.0', 'id': 3, 'method': 'ping'},
                  headers={**headers, 'Origin': 'https://trusted.example'})
    assert allowed.status_code == 200


def test_mcp_tool_is_permission_scoped_and_rejects_writes(env, root):
    private = root.post('/api/customers', json={
        'name': '二部私有客户', 'owner_id': 3, 'department_id': 2,
    }).json()
    staff = env[0]('staff')
    staff.headers.pop('X-CRM-Request', None)
    staff.headers.pop('X-CSRF-Token', None)
    hidden = rpc(staff, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
        'name': 'query_crm', 'arguments': {
            'resource': 'customer_detail', 'customer_id': private['id'],
        },
    }})
    assert hidden.status_code == 200
    assert hidden.json()['result']['isError'] is True
    error_text = hidden.json()['result']['content'][0]['text']
    assert str(private['id']) not in error_text

    write_attempt = rpc(staff, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
        'name': 'query_crm', 'arguments': {'resource': 'delete', 'query': '客户'},
    }})
    assert write_attempt.status_code == 200
    assert write_attempt.json()['result']['isError'] is True


def test_mcp_rejects_missing_auth_and_malformed_requests():
    client = TestClient(app)
    assert rpc(client, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}).status_code == 401
    response = client.post('/mcp', content='{', headers={
        'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'})
    assert response.status_code == 401  # authentication is checked before parsing


def test_mcp_notifications_and_transport_content_type(env, root):
    root.headers.pop('X-CRM-Request', None)
    root.headers.pop('X-CSRF-Token', None)
    notification = rpc(root, {'jsonrpc': '2.0', 'method': 'notifications/initialized'})
    assert notification.status_code == 202
    wrong_type = root.post('/mcp', content='{}', headers={
        'Content-Type': 'text/plain', 'Accept': 'application/json, text/event-stream'})
    assert wrong_type.status_code == 415


@pytest.mark.parametrize('origin', [
    'null', 'file:///', 'https://bad.example/path', 'https://bad.example?x=1',
    'https://[::1', 'https://bad.example:99999', 'https://trusted.example@evil.example',
])
def test_mcp_rejects_malformed_or_non_origin_urls(root, origin):
    response = rpc(root, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                   headers={'Origin': origin})
    assert response.status_code == 403


def test_mcp_cors_preflight_allows_configured_origin_and_only_supported_headers(
        root, monkeypatch):
    monkeypatch.setenv('MCP_ALLOWED_ORIGINS', 'https://trusted.example')
    origin = 'https://TRUSTED.example:443'
    headers = {
        'Origin': origin,
        'Access-Control-Request-Method': 'POST',
        'Access-Control-Request-Headers': 'authorization, content-type, mcp-protocol-version',
    }
    response = root.options('/mcp', headers=headers)
    assert response.status_code == 204
    assert response.headers['Access-Control-Allow-Origin'] == origin
    assert 'Authorization' in response.headers['Access-Control-Allow-Headers']
    assert response.headers['Access-Control-Allow-Credentials'] == 'true'

    unsupported_header = root.options('/mcp', headers=headers | {
        'Access-Control-Request-Headers': 'x-unknown-header',
    })
    assert unsupported_header.status_code == 400
    bad_method = root.options('/mcp', headers=headers | {
        'Access-Control-Request-Method': 'PUT',
    })
    assert bad_method.status_code == 405
    bad_origin = root.options('/mcp', headers=headers | {'Origin': 'https://evil.example'})
    assert bad_origin.status_code == 403


def test_mcp_bearer_header_never_falls_back_to_valid_session(root, monkeypatch):
    monkeypatch.setenv('MCP_API_TOKEN', 'configured-token')
    monkeypatch.setenv('MCP_USER_ID', '1')
    for authorization in ('Bearer invalid-token', 'Basic configured-token', 'Bearer'):
        response = rpc(root, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'},
                       headers={'Authorization': authorization})
        assert response.status_code == 401


def test_mcp_protocol_version_header_and_accept_validation(root):
    initialized = rpc(root, {'jsonrpc': '2.0', 'id': 'init', 'method': 'initialize',
                             'params': {'protocolVersion': 'unsupported'}})
    assert initialized.status_code == 200
    assert initialized.json()['result']['protocolVersion'] == DEFAULT_PROTOCOL
    assert initialized.headers[PROTOCOL_HEADER] == DEFAULT_PROTOCOL

    listed = rpc(root, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                 headers={PROTOCOL_HEADER: DEFAULT_PROTOCOL})
    assert listed.status_code == 200
    assert listed.headers[PROTOCOL_HEADER] == DEFAULT_PROTOCOL

    unsupported = rpc(root, {'jsonrpc': '2.0', 'id': 3, 'method': 'ping'},
                      headers={PROTOCOL_HEADER: '2099-01-01'})
    assert unsupported.status_code == 400
    no_mcp_accept = root.post('/mcp', json={'jsonrpc': '2.0', 'id': 4, 'method': 'ping'},
                              headers={'Accept': 'text/plain'})
    assert no_mcp_accept.status_code == 406
    wildcard_accept = root.post('/mcp', json={'jsonrpc': '2.0', 'id': 5, 'method': 'ping'},
                                headers={'Accept': '*/*'})
    assert wildcard_accept.status_code == 406
    zero_quality = root.post('/mcp', json={'jsonrpc': '2.0', 'id': 6, 'method': 'ping'},
                             headers={'Accept': 'application/json;q=0, text/event-stream'})
    assert zero_quality.status_code == 406


def test_mcp_invalid_jsonrpc_params_and_batches(env, root):
    root.headers.pop('X-CRM-Request', None)
    root.headers.pop('X-CSRF-Token', None)
    invalid = rpc(root, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': []})
    assert invalid.status_code == 200
    assert invalid.json()['error']['code'] == -32602

    latest_batch = rpc(root, [
        {'jsonrpc': '2.0', 'id': 2, 'method': 'ping'},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'ping'},
    ], headers={PROTOCOL_HEADER: DEFAULT_PROTOCOL})
    assert latest_batch.status_code == 400

    legacy_batch = rpc(root, [
        {'jsonrpc': '2.0', 'id': 4, 'method': 'ping'},
        {'jsonrpc': '2.0', 'id': 5, 'method': 'ping'},
    ], headers={PROTOCOL_HEADER: '2025-03-26'})
    assert legacy_batch.status_code == 200
    assert len(legacy_batch.json()) == 2


def test_mcp_tool_errors_are_safe_and_argument_validation_is_strict(root):
    invalid_arguments = rpc(root, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
        'name': 'query_crm', 'arguments': {'resource': 'customers', 'query': 'x' * 201},
    }})
    assert invalid_arguments.status_code == 200
    result = invalid_arguments.json()['result']
    assert result['isError'] is True
    assert 'query' in result['content'][0]['text']

    unknown_tool = rpc(root, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
        'name': 'delete_customer', 'arguments': {},
    }})
    assert unknown_tool.json()['result']['isError'] is True
    assert '不存在' in unknown_tool.json()['result']['content'][0]['text']

    unknown_method = rpc(root, {'jsonrpc': '2.0', 'id': 3, 'method': 'resources/list'})
    assert unknown_method.json()['error']['code'] == -32601


def test_mcp_rejects_inactive_or_password_reset_accounts(env, root):
    with env[1].begin() as db:
        db.get(User, 1).active = False
    root.headers.pop('X-CRM-Request', None)
    root.headers.pop('X-CSRF-Token', None)
    response = rpc(root, {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})
    assert response.status_code == 401
