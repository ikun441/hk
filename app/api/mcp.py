"""Stateless, read-only MCP server over Streamable HTTP."""
import hmac
import ipaddress
import json
import logging
import os
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from ..auth import digest
from ..core import now
from ..db import get_db
from ..models import LoginSession, User
from ..services import chat_service
from ..services.chat_service import ReadQuery

router = APIRouter(tags=['MCP'])
LOGGER = logging.getLogger('crm.mcp')
DEFAULT_PROTOCOL = '2025-11-25'
ASSUMED_PROTOCOL = '2025-03-26'
SUPPORTED_PROTOCOLS = (DEFAULT_PROTOCOL, '2025-06-18', '2025-03-26')
PROTOCOL_HEADER = 'MCP-Protocol-Version'
_CORS_HEADERS = ', '.join((
    'Authorization', 'Content-Type', PROTOCOL_HEADER,
))
TOOLS = [{
    'name': 'query_crm',
    'title': '只读查询 CRM',
    'description': ('在当前账号权限范围内查询客户统计、客户列表与档案、沟通记录、'
                    '审批记录或知识库。只读；不会修改或导出数据。知识库使用外部嵌入服务时，'
                    'MCP 不会代替用户授权外发。'),
    'inputSchema': {
        'type': 'object',
        'properties': {
            'resource': {'type': 'string', 'enum': [
                'overview', 'customers', 'customer_detail', 'messages', 'requests', 'knowledge']},
            'query': {'type': 'string', 'maxLength': 200, 'description': '名称、行业、聊天关键词或知识库问题'},
            'customer_id': {'type': 'integer', 'minimum': 1},
            'status': {'type': 'string', 'enum': [
                '', 'potential', 'following', 'cooperating', 'closed', 'pending', 'approved', 'rejected']},
            'followup_due': {'type': 'boolean'},
            'limit': {'type': 'integer', 'minimum': 1, 'maximum': 20},
        },
        'required': ['resource'],
        'additionalProperties': False,
    },
    'annotations': {
        'readOnlyHint': True,
        'destructiveHint': False,
        'idempotentHint': True,
        'openWorldHint': False,
    },
}]


def _canonical_origin(value):
    """Return a strict origin string, or None for malformed/untrusted input.

    ``Origin`` is an origin tuple, never an arbitrary URL.  Parsing it strictly
    avoids ``urlsplit`` raising on malformed IPv6 and prevents path/query based
    allow-list bypasses.
    """
    if (not isinstance(value, str) or not value or ',' in value
            or any(char.isspace() or ord(char) < 32 for char in value)
            or '?' in value or '#' in value):
        return None
    try:
        parsed = urlsplit(value)
        # Accessing ``port`` validates malformed and out-of-range ports.
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname
            or parsed.username or parsed.password or parsed.path not in ('', '/')
            or parsed.query or parsed.fragment):
        return None
    scheme = parsed.scheme.lower()
    host = parsed.hostname.rstrip('.').lower()
    if ':' in host:
        try:
            host = f'[{ipaddress.IPv6Address(host).compressed}]'
        except ValueError:
            return None
    elif not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*', host):
        return None
    if port is None or (scheme == 'http' and port == 80) or (scheme == 'https' and port == 443):
        suffix = ''
    else:
        suffix = f':{port}'
    return f'{scheme}://{host}{suffix}'


def _origin_allowed(request: Request):
    origin = request.headers.get('origin')
    if not origin:
        return True
    canonical = _canonical_origin(origin)
    if canonical is None:
        return False
    configured = set()
    for value in os.getenv('MCP_ALLOWED_ORIGINS', '').split(','):
        item = _canonical_origin(value.strip())
        if item:
            configured.add(item)
    if canonical in configured:
        return True
    host = request.headers.get('host', '')
    try:
        request_origin = _canonical_origin(f'{request.url.scheme}://{host}')
    except ValueError:
        request_origin = None
    return canonical == request_origin


def _cors_headers(request: Request):
    origin = request.headers.get('origin')
    if not origin or not _origin_allowed(request):
        return {}
    return {
        'Access-Control-Allow-Origin': origin,
        'Access-Control-Allow-Credentials': 'true',
        'Access-Control-Allow-Methods': 'POST, OPTIONS',
        'Access-Control-Allow-Headers': _CORS_HEADERS,
        'Access-Control-Expose-Headers': PROTOCOL_HEADER,
        'Access-Control-Max-Age': '600',
        'Vary': 'Origin',
    }


def _principal(request: Request, db):
    """Authenticate a bound service token or an existing CRM browser session."""
    authorization = request.headers.get('authorization', '').strip()
    if authorization:
        scheme, _, supplied = authorization.partition(' ')
        # An Authorization header is authoritative.  Never fall back to a
        # browser cookie when a caller sent an invalid/unknown scheme.
        if scheme.lower() != 'bearer' or not supplied.strip():
            return None
        expected = os.getenv('MCP_API_TOKEN', '')
        configured_user = os.getenv('MCP_USER_ID', '')
        supplied = supplied.strip()
        if (not expected or not configured_user
                or not hmac.compare_digest(supplied.encode('utf-8'), expected.encode('utf-8'))):
            return None
        try:
            user_id = int(configured_user)
        except ValueError:
            return None
        user = db.get(User, user_id)
        return user if user and user.active and not user.deleted and not user.must_change_password else None

    token = request.cookies.get('crm_session', '')
    session = db.get(LoginSession, digest(token)) if token else None
    if not session or session.expires_at <= now():
        return None
    user = db.get(User, session.user_id)
    if not user or not user.active or user.deleted or user.must_change_password:
        return None
    return user


def _error(request_id, code, message):
    return {'jsonrpc': '2.0', 'id': request_id,
            'error': {'code': code, 'message': message}}


def _protocol_header_error(request: Request):
    value = request.headers.get(PROTOCOL_HEADER)
    if value and value not in SUPPORTED_PROTOCOLS:
        return JSONResponse(_error(None, -32000, 'Unsupported MCP protocol version'), status_code=400,
                            headers=_cors_headers(request))
    return None


def _accepts_streamable_http(request: Request):
    accepted = set()
    for part in request.headers.get('accept', '').split(','):
        media_type, *parameters = part.split(';')
        quality = 1.0
        for parameter in parameters:
            key, separator, value = parameter.strip().partition('=')
            if separator and key.lower() == 'q':
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0
        if quality > 0:
            accepted.add(media_type.strip().lower())
    return {'application/json', 'text/event-stream'} <= accepted


def _tool_call(db, user, params):
    if not isinstance(params, dict) or not isinstance(params.get('name'), str):
        return {'content': [{'type': 'text', 'text': '无效的工具参数'}], 'isError': True}
    if params['name'] != 'query_crm':
        return {'content': [{'type': 'text', 'text': '不存在此 MCP 工具'}], 'isError': True}
    try:
        args = params.get('arguments', {})
        if not isinstance(args, dict):
            raise ValueError('arguments 必须是对象')
        query = ReadQuery.model_validate(args)
        data, sources = chat_service.execute_query(db, user, query, external_consent=False)
        payload = {'resource': query.resource, 'data': data, 'sources': sources, 'read_only': True}
        text = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        return {'content': [{'type': 'text', 'text': text}], 'structuredContent': payload}
    except Exception as exc:
        from fastapi import HTTPException
        if isinstance(exc, HTTPException):
            message = str(exc.detail)
        elif isinstance(exc, (ValueError, TypeError)):
            message = str(exc)
        else:
            LOGGER.exception('MCP read tool failed')
            message = '查询失败，请稍后重试'
        return {'content': [{'type': 'text', 'text': message}], 'isError': True}


def _dispatch(message, db, user, protocol_header=None):
    if not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or not isinstance(message.get('method'), str):
        return _error(message.get('id') if isinstance(message, dict) else None, -32600, 'Invalid Request')
    has_id = 'id' in message
    request_id = message.get('id')
    if has_id and (isinstance(request_id, (dict, list, bool)) or request_id is None):
        return _error(request_id, -32600, 'Invalid Request')
    method = message['method']
    params = message.get('params', {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, 'Invalid params') if has_id else None
    if method == 'notifications/initialized' or method == 'notifications/cancelled':
        return None
    if method == 'initialize':
        if not has_id:
            return None
        requested = params.get('protocolVersion')
        # During initialize the client offers a version in the JSON-RPC params;
        # subsequent requests carry the negotiated version in the HTTP header.
        protocol = requested if requested in SUPPORTED_PROTOCOLS else (protocol_header or DEFAULT_PROTOCOL)
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {
            'protocolVersion': protocol,
            'capabilities': {'tools': {'listChanged': False}},
            'serverInfo': {'name': 'qike-crm', 'title': '企客 CRM MCP', 'version': '1.0.0'},
            'instructions': '所有查询按已认证 CRM 用户的当前权限执行；服务器仅提供只读工具。',
        }}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {}} if has_id else None
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {'tools': TOOLS}} if has_id else None
    if method == 'tools/call':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': _tool_call(db, user, params)} if has_id else None
    if not has_id:
        return None
    return _error(request_id, -32601, 'Method not found')


@router.post('/mcp')
async def handle_mcp(request: Request, db=Depends(get_db)):
    if not _origin_allowed(request):
        return JSONResponse(_error(None, -32000, 'Origin not allowed'), status_code=403)
    principal = _principal(request, db)
    if principal is None:
        return JSONResponse(_error(None, -32001, 'Unauthorized'), status_code=401,
                            headers={'WWW-Authenticate': 'Bearer', **_cors_headers(request)})
    protocol_error = _protocol_header_error(request)
    if protocol_error:
        return protocol_error
    if not _accepts_streamable_http(request):
        return JSONResponse(_error(None, -32000,
                                   'Accept must include application/json and text/event-stream'),
                            status_code=406, headers=_cors_headers(request))
    content_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    if content_type not in ('application/json', 'application/json-rpc'):
        return JSONResponse(_error(None, -32700, 'Content-Type must be application/json'), status_code=415,
                            headers=_cors_headers(request))
    try:
        message = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return JSONResponse(_error(None, -32700, 'Parse error'), status_code=400,
                            headers=_cors_headers(request))
    protocol_header = request.headers.get(PROTOCOL_HEADER)
    if isinstance(message, list):
        # Batching was supported by 2025-03-26 and removed in 2025-06-18.
        protocol = protocol_header or ASSUMED_PROTOCOL
        if protocol != ASSUMED_PROTOCOL or not message:
            return JSONResponse(_error(None, -32600, 'Invalid Request'), status_code=400,
                                headers=_cors_headers(request))
        results = [result for item in message
                   if (result := _dispatch(item, db, principal, protocol)) is not None]
        if not results:
            return Response(status_code=202, headers=_cors_headers(request))
        response_headers = _cors_headers(request)
        response_headers[PROTOCOL_HEADER] = protocol
        return JSONResponse(results, headers=response_headers)
    result = _dispatch(message, db, principal, protocol_header)
    if result is None:
        return Response(status_code=202, headers=_cors_headers(request))
    response_headers = _cors_headers(request)
    if isinstance(result, dict) and result.get('result', {}).get('protocolVersion'):
        response_headers[PROTOCOL_HEADER] = result['result']['protocolVersion']
    else:
        response_headers[PROTOCOL_HEADER] = protocol_header or ASSUMED_PROTOCOL
    return JSONResponse(result, headers=response_headers)


@router.options('/mcp')
def mcp_options(request: Request):
    if not _origin_allowed(request):
        return Response(status_code=403)
    requested_method = request.headers.get('access-control-request-method', '').upper()
    if requested_method and requested_method not in ('POST',):
        return Response(status_code=405, headers=_cors_headers(request))
    requested_headers = {item.strip().lower() for item in
                         request.headers.get('access-control-request-headers', '').split(',') if item.strip()}
    allowed_headers = {item.strip().lower() for item in _CORS_HEADERS.split(',')}
    if requested_headers - allowed_headers:
        return Response(status_code=400, headers=_cors_headers(request))
    return Response(status_code=204, headers=_cors_headers(request))


@router.get('/mcp')
def mcp_get_not_supported(request: Request):
    if not _origin_allowed(request):
        return Response(status_code=403)
    return Response(status_code=405, headers={'Allow': 'POST, OPTIONS', **_cors_headers(request)})


@router.delete('/mcp')
def mcp_delete_not_supported(request: Request):
    if not _origin_allowed(request):
        return Response(status_code=403)
    return Response(status_code=405, headers={'Allow': 'POST, OPTIONS', **_cors_headers(request)})
