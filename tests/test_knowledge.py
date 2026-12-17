from app.services import knowledge_service
from app.services.knowledge_service import chunks, embed
from app.models import Assignment, Customer


def create_document(client, title, content, department_id=None, source='测试资料'):
    return client.post('/api/admin/knowledge', json={
        'title': title,
        'content': content,
        'source': source,
        'department_id': department_id,
    })


def test_local_vector_similarity_and_chunk_overlap():
    query = embed('客户如何准备首次申报材料')
    document = embed('首次申报材料准备清单：营业执照、银行信息和开票资料')
    unrelated = embed('员工考勤制度与年假申请流程')
    related_score = sum(a * document.get(index, 0) for index, a in query.items())
    unrelated_score = sum(a * unrelated.get(index, 0) for index, a in query.items())
    assert related_score > unrelated_score
    assert related_score >= 0.08 > unrelated_score
    assert len(query) < 8192
    assert abs(sum(value * value for value in query.values()) - 1) < 1e-9
    text = '甲' * 1900
    parts = chunks(text)
    assert len(parts) > 1
    assert parts[0][-120:] == parts[1][:120]


def test_department_scoped_search_and_admin_management(env, root):
    dept_one = create_document(root, '一部客户申报流程', '首次申报请准备营业执照、银行账户信息和开票资料。', 1)
    dept_two = create_document(root, '二部内部资料', '测试用的二部服务资料。', 2)
    assert dept_one.status_code == 201, dept_one.text
    assert dept_two.status_code == 201, dept_two.text
    id_one, id_two = dept_one.json()['id'], dept_two.json()['id']

    staff = env[0]('staff')
    other = env[0]('other')
    first_results = staff.post('/api/knowledge/search', json={'query': '首次申报需要哪些资料'}).json()['items']
    other_results = other.post('/api/knowledge/search', json={'query': '申报资料 二部服务'}).json()['items']
    assert any(item['document_id'] == id_one for item in first_results)
    assert all(item['document_id'] != id_two for item in first_results)
    assert all(item['document_id'] != id_one for item in other_results)

    manager = env[0]('manager')
    listed = manager.get('/api/admin/knowledge').json()['items']
    assert any(item['id'] == id_one for item in listed)
    assert all(item['id'] != id_two for item in listed)
    assert manager.get(f'/api/admin/knowledge/{id_two}').status_code == 404
    assert manager.put(f'/api/admin/knowledge/{id_two}', json={
        'title': '越权修改', 'content': '不允许', 'source': '', 'department_id': 1,
    }).status_code == 404


def test_ai_proposal_includes_server_generated_knowledge_citations(root, customer, message):
    result = create_document(
        root, '财税服务费用说明',
        '服务费用明细会根据服务范围和办理事项确认。首次申报请先整理营业执照及开票资料。',
    )
    assert result.status_code == 201, result.text

    response = root.post(f"/api/customers/{customer['id']}/analyze", json={'external_consent': True})
    assert response.status_code == 201, response.text
    proposal = response.json()['proposal']
    assert proposal['knowledge_citations']
    citation = proposal['knowledge_citations'][0]
    assert citation['document_id'] == result.json()['id']
    assert citation['chunk_id'] > 0
    assert citation['title'] == '财税服务费用说明'
    approved = root.post(f"/api/requests/{response.json()['id']}/review", json={
        'action': 'approve', 'expected_version': 0,
    })
    assert approved.status_code == 200, approved.text
    assert approved.json()['proposal']['knowledge_citations'][0]['document_id'] == result.json()['id']


def test_non_admin_cannot_manage_knowledge(env, root):
    response = create_document(root, '全局手册', '所有人均可检索的业务资料。')
    assert response.status_code == 201
    employee = env[0]('staff')
    assert employee.get('/api/admin/knowledge').status_code == 403
    assert employee.post('/api/admin/knowledge', json={
        'title': '越权', 'content': '越权内容',
    }).status_code == 403


def test_cross_department_customer_assignment_does_not_expand_knowledge_acl(env, root):
    create_document(root, '一部资料', '客户首次申报准备资料和办理流程。', 1)
    cross_department = create_document(root, '二部资料', '客户二部独有的申报材料和流程。', 2)
    customer_response = root.post('/api/customers', json={
        'name': '跨部门授权客户', 'owner_id': 3, 'department_id': 2,
    })
    assert customer_response.status_code == 201, customer_response.text
    customer_id = customer_response.json()['id']
    with env[1].begin() as db:
        db.add(Assignment(user_id=2, customer_id=customer_id))

    staff = env[0]('staff')
    results = staff.post('/api/knowledge/search', json={
        'customer_id': customer_id, 'query': '申报材料和流程',
    })
    assert results.status_code == 200, results.text
    assert all(item['document_id'] != cross_department.json()['id'] for item in results.json()['items'])


def test_embedding_provider_settings_consent_and_secret_redaction(root, monkeypatch):
    monkeypatch.setenv(knowledge_service.EXTERNAL_KEY_NAME, '')
    monkeypatch.setattr(knowledge_service, 'store_api_key',
                        lambda value: (monkeypatch.setenv(knowledge_service.EXTERNAL_KEY_NAME, value)
                                       if value else monkeypatch.delenv(knowledge_service.EXTERNAL_KEY_NAME, raising=False)))
    settings = root.put('/api/admin/knowledge/settings', json={
        'provider': 'openai_compatible', 'model': 'text-embedding-3-small',
        'base_url': 'https://embedding.example/v1', 'api_key': 'test-secret-key',
        'clear_api_key': False,
    })
    assert settings.status_code == 200, settings.text
    assert 'test-secret-key' not in settings.text
    assert root.get('/api/admin/knowledge/settings').json()['api_key_configured'] is True

    calls = []
    def fake_external(texts, config):
        calls.extend(texts)
        return [{'0': 1.0, '1': 0.0} for _ in texts]
    monkeypatch.setattr(knowledge_service, '_external', fake_external)

    payload = {'title': '外部嵌入资料', 'content': '首次申报请准备营业执照和开票资料。'}
    denied = root.post('/api/admin/knowledge', json=payload)
    assert denied.status_code == 409
    assert calls == []
    created = root.post('/api/admin/knowledge', json=payload | {
        'external_embedding_consent': True,
    })
    assert created.status_code == 201, created.text
    assert calls == [payload['content']]

    denied_search = root.post('/api/knowledge/search', json={'query': '首次申报需要准备什么？'})
    assert denied_search.status_code == 409
    searched = root.post('/api/knowledge/search', json={
        'query': '首次申报需要准备什么？', 'external_embedding_consent': True,
    })
    assert searched.status_code == 200, searched.text
    assert calls[-1] == '首次申报需要准备什么？'

    no_reindex_consent = root.post('/api/admin/knowledge/settings/reindex', json={})
    assert no_reindex_consent.status_code == 409
    reindexed = root.post('/api/admin/knowledge/settings/reindex', json={
        'external_consent': True,
    })
    assert reindexed.status_code == 200, reindexed.text
    assert reindexed.json()['document_count'] == 1
    assert root.get('/api/admin/knowledge/settings').json()['outdated_documents'] == 0


def test_local_multilingual_model_is_available_in_fastembed():
    from fastembed import TextEmbedding
    available = {row['model'] for row in TextEmbedding.list_supported_models()}
    assert knowledge_service.LOCAL_MODEL in available


def test_embedding_key_is_saved_atomically_with_restricted_permissions(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_service, 'ROOT', tmp_path)
    monkeypatch.delenv(knowledge_service.EXTERNAL_KEY_NAME, raising=False)
    env_file = tmp_path / '.env'
    env_file.write_text('KNOWLEDGE_EMBEDDING_API_KEY=old-value\nOTHER=value\n')
    knowledge_service.store_api_key('sk-test-value')
    import stat
    from dotenv import dotenv_values
    saved = dotenv_values(env_file)
    assert 'AI_MODE' not in saved
    assert saved['OTHER'] == 'value'
    assert saved[knowledge_service.EXTERNAL_KEY_NAME] == 'sk-test-value'
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    knowledge_service.store_api_key('')
    assert knowledge_service.EXTERNAL_KEY_NAME not in dotenv_values(env_file)


def test_knowledge_folders_match_document_scope_and_filter(env, root):
    global_folder = root.post('/api/admin/knowledge/folders', json={'name': '全局资料'})
    dept_folder = root.post('/api/admin/knowledge/folders', json={
        'name': '一部资料', 'department_id': 1,
    })
    assert global_folder.status_code == 201, global_folder.text
    assert dept_folder.status_code == 201, dept_folder.text
    global_doc = root.post('/api/admin/knowledge', json={
        'title': '全局办理指南', 'content': '全局服务办理说明。',
        'folder_id': global_folder.json()['id'],
    })
    dept_doc = root.post('/api/admin/knowledge', json={
        'title': '一部申报指南', 'content': '一部服务办理说明。', 'department_id': 1,
        'folder_id': dept_folder.json()['id'],
    })
    assert global_doc.status_code == 201, global_doc.text
    assert dept_doc.status_code == 201, dept_doc.text
    mismatch = root.post('/api/admin/knowledge', json={
        'title': '范围不匹配', 'content': '不应写入。', 'department_id': 2,
        'folder_id': dept_folder.json()['id'],
    })
    assert mismatch.status_code == 422
    filtered = root.get(f"/api/admin/knowledge?folder_id={dept_folder.json()['id']}")
    assert [doc['id'] for doc in filtered.json()['items']] == [dept_doc.json()['id']]
    assert root.get(f"/api/admin/knowledge/{dept_doc.json()['id']}").json()['folder_id'] == dept_folder.json()['id']

    department_admin = env[0]('manager')
    assert [f['id'] for f in department_admin.get('/api/admin/knowledge/folders').json()] == [dept_folder.json()['id']]
    assert department_admin.get(f"/api/admin/knowledge?folder_id={global_folder.json()['id']}").status_code == 404


def test_ai_analysis_calls_external_embedding_only_after_consent(root, customer, message, monkeypatch):
    monkeypatch.setenv(knowledge_service.EXTERNAL_KEY_NAME, 'unused-secret')
    monkeypatch.setattr(knowledge_service, 'store_api_key', lambda value: None)
    saved = root.put('/api/admin/knowledge/settings', json={
        'provider': 'openai_compatible', 'model': 'text-embedding-3-small',
        'base_url': 'https://embedding.example/v1', 'api_key': '', 'clear_api_key': False,
    })
    assert saved.status_code == 200, saved.text
    calls = []
    def fake_external(texts, config):
        calls.extend(texts)
        return [{'0': 1.0, '1': 0.0} for _ in texts]
    monkeypatch.setattr(knowledge_service, '_external', fake_external)
    result = root.post(f"/api/customers/{customer['id']}/analyze", json={'external_consent': True})
    assert result.status_code == 201, result.text
    assert calls
