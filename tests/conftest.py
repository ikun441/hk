import os
import json
from pathlib import Path
import sys
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from app.main import app
from app.db import Base,get_db
from app.models import Role,User,Department
from app.auth import hasher
from app.models import Setting


class _ProviderResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f'provider status {self.status_code}')

    def json(self):
        return self._payload


def _proposal_response(body):
    import json
    from app.services.jungian_service import DIMS
    try:
        payload = json.loads(body['messages'][1]['content'])
    except Exception:
        payload = {}
    ids = payload.get('scoring_message_ids') or []
    messages = payload.get('messages') or []
    customer_messages = [m for m in messages if m.get('speaker') == 'customer']
    evidence_id = ids[0] if ids else (customer_messages[0].get('id') if customer_messages else (messages[0].get('id') if messages else 1))
    evidence_quote = next((m.get('content', '') for m in customer_messages if m.get('id') == evidence_id), '')
    structured = any(token in evidence_quote for token in ('表格', '清单', '责任', '时限', '可执行', '费用明细'))
    updates = {dim: 0 for dim in DIMS}
    analysis = {dim: {'confidence': 'insufficient', 'reasoning': '没有此维度的明确客户线索',
                     'expression_tip': '', 'evidence': []} for dim in DIMS}
    if structured and evidence_id and evidence_quote:
        updates['Te'] = 2
        analysis['Te'] = {'confidence': 'low', 'reasoning': '客户明确要求结构化信息',
                          'expression_tip': '先给表格和行动清单',
                          'evidence': [{'message_id': evidence_id, 'quote': evidence_quote}]}
    return {
        'customer_id': payload.get('customer_id', 1),
        'evidence_message_ids': [evidence_id],
        'business_profile_updates': {'concerns': ['需要确认服务费用明细']} if '费用明细' in evidence_quote else {},
        'jungian_updates': updates,
        'jungian_analysis': analysis,
        'jungian_guidance': {'summary': '根据原文线索组织表达',
                            'dimensions': ['Te'] if structured else [],
                            'wording_tips': ['使用表格和清单'] if structured else [],
                            'basis': 'proposal_preview' if structured else 'insufficient'},
        'knowledge_citations': [],
        'needs_summary': '',
        'suggested_reply': '我们会提供结构化的服务说明和清单。' if structured else '我们会提供清晰的服务说明。',
        'avoid_reply': '',
        'questions': [],
        'next_steps': [],
        'reasoning_summary': '基于客户原文生成结构化建议。',
    }


class _FakeProviderClient:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, **kwargs):
        body = kwargs.get('json') or {}
        if url.endswith('/embeddings'):
            texts = body.get('input') or []
            return _ProviderResponse({'data': [{'index': i, 'embedding': [1.0, 0.0]} for i, _ in enumerate(texts)]})
        system = ((body.get('messages') or [{}])[0].get('content') or '')
        if 'CRM 只读查询规划器' in system:
            question = ((body.get('messages') or [{}, {}])[1].get('content') or '')
            try:
                requested = json.loads(question).get('question', '')
            except Exception:
                requested = ''
            resource = 'customer_detail' if '客户' in requested and any(word in requested for word in ('信息', '档案', '业务')) else 'overview'
            if '记录' in requested or '沟通' in requested:
                resource = 'messages'
            if '知识' in requested or '申报' in requested or '材料' in requested:
                resource = 'knowledge'
            plan = {'queries': [{'resource': resource, 'query': requested[:200],
                                 'customer_id': None, 'status': '', 'followup_due': False, 'limit': 10}]}
            return _ProviderResponse({'choices': [{'message': {'content': json.dumps(plan, ensure_ascii=False)}, 'finish_reason': 'stop'}]})
        if 'CRM 只读查询助手' in system:
            return _ProviderResponse({'choices': [{'message': {'content': '已根据当前授权范围查询并返回结果。'}, 'finish_reason': 'stop'}]})
        return _ProviderResponse({'choices': [{'message': {'content': json.dumps(_proposal_response(body), ensure_ascii=False)}, 'finish_reason': 'stop'}]})

PASSWORD='TestOnly-Password-438!'


@pytest.fixture(autouse=True)
def fake_provider(monkeypatch):
    """Use a deterministic OpenAI-compatible HTTP boundary for tests.

    Production code still takes the real-provider path; this fixture only replaces
    the network client so tests never depend on a vendor or local model process.
    """
    monkeypatch.setenv('AI_API_KEY', 'test-provider-key')
    monkeypatch.setenv('KNOWLEDGE_EMBEDDING_API_KEY', 'test-embedding-key')
    monkeypatch.setenv('AI_BASE_URL', 'https://provider.test/v1')
    monkeypatch.setenv('AI_MODEL', 'test-model')
    import httpx
    monkeypatch.setattr(httpx, 'Client', _FakeProviderClient)

@pytest.fixture
def env(tmp_path):
    engine=create_engine(f'sqlite:///{tmp_path / "test.sqlite3"}',connect_args={'check_same_thread':False,'timeout':20})
    @event.listens_for(engine,'connect')
    def pragmas(c,r):
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA journal_mode=WAL')
    Base.metadata.create_all(engine)
    factory=sessionmaker(engine,expire_on_commit=False)
    with factory.begin() as db:
        roles={r:Role(name=r) for r in ['superadmin','admin','employee','readonly']}
        db.add_all(roles.values())
        db.add_all([Department(id=1,name='服务一部'),Department(id=2,name='服务二部')])
        db.flush()
        for uid,name,role,scope,dept in [(1,'root','superadmin','all',None),(2,'staff','employee','own',1),(3,'other','employee','own',2),(4,'reader','readonly','department',1),(5,'manager','admin','department',1),(6,'assigned','employee','assigned',2)]:
            db.add(User(id=uid,username=name,display_name=name,password_hash=hasher.hash(PASSWORD),roles=[roles[role]],scope=scope,department_id=dept,must_change_password=False))
        db.add_all([
            Setting(key='external_ai_enabled', value=True),
            Setting(key='data_policy', value='测试环境仅使用合成数据。'),
        ])
    def override():
        with factory() as db:
            try:
                yield db
            except Exception:
                db.rollback()
                raise
    app.dependency_overrides[get_db]=override
    def client(name='root'):
        c=TestClient(app)
        result=c.post('/api/auth/login',json={'username':name,'password':PASSWORD},headers={'X-CRM-Request':'1'})
        assert result.status_code==200,result.text
        c.headers.update({'X-CRM-Request':'1','X-CSRF-Token':result.json()['csrf_token']})
        return c
    yield client,factory
    app.dependency_overrides.clear()
    engine.dispose()

@pytest.fixture
def root(env):
    return env[0]()

@pytest.fixture
def customer(root):
    r=root.post('/api/customers',json={'name':'星河科技','owner_id':2,'department_id':1})
    assert r.status_code==201,r.text
    return r.json()

@pytest.fixture
def message(root,customer):
    r=root.post(f'/api/customers/{customer["id"]}/messages',json={'speaker':'customer','sent_at':'2026-11-15T09:30:00+08:00','content':'请发服务费用明细，我关心响应及时性。'})
    assert r.status_code==201,r.text
    return r.json()['message']
