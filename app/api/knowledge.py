import re

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, select

from ..auth import admin, audit, current_user, get_customer
from ..db import get_db
from ..models import (Department, KnowledgeChunk, KnowledgeDocument,
                      KnowledgeDocumentFolder, KnowledgeFolder, Setting)
from ..schemas import (KnowledgeDocumentIn, KnowledgeEmbeddingSettingsIn,
                       KnowledgeFolderIn, KnowledgeReindexIn, KnowledgeSearchIn)
from ..services import knowledge_service
from .common import page_query, serialize

router = APIRouter(prefix='/api/admin/knowledge', tags=['向量知识库'])
search_router = APIRouter(prefix='/api/knowledge', tags=['向量知识库'])


def _can_manage(user, document):
    return user.role == 'superadmin' or (
        user.role == 'admin' and user.department_id is not None
        and document.department_id == user.department_id
    )


def _scope_department(user, requested):
    if user.role == 'superadmin':
        return requested
    admin(user)
    if user.department_id is None:
        raise HTTPException(403, '管理员必须先分配所属部门')
    if requested is not None and requested != user.department_id:
        raise HTTPException(403, '管理员只能管理本部门知识文档')
    return user.department_id


def _document_data(db, document):
    count = db.scalar(select(func.count()).select_from(KnowledgeChunk).where(
        KnowledgeChunk.document_id == document.id
    )) or 0
    folder_id = db.scalar(select(KnowledgeDocumentFolder.folder_id).where(
        KnowledgeDocumentFolder.document_id == document.id
    ))
    return serialize(document, 'id title source department_id created_by created_at updated_at') | {
        'chunk_count': count, 'active': True, 'folder_id': folder_id,
    }


@router.get('/settings')
def get_knowledge_settings(user=Depends(current_user), db=Depends(get_db)):
    admin(user)
    settings = knowledge_service.embedding_settings(db)
    return settings | {
        'api_key_configured': bool(knowledge_service.external_api_key()),
        'model_downloaded': knowledge_service.model_downloaded(),
        'outdated_documents': knowledge_service.outdated_document_count(db),
    }


@router.put('/settings')
def save_knowledge_settings(data: KnowledgeEmbeddingSettingsIn,
                            user=Depends(current_user), db=Depends(get_db)):
    admin(user, super_only=True)
    if data.clear_api_key and data.api_key:
        raise HTTPException(422, '不能在同一次保存中同时设置和清除 API Key')
    if data.provider == 'openai_compatible':
        model = data.model.strip()
        if not model or not re.fullmatch(r'[\w./:-]{1,80}', model):
            raise HTTPException(422, '模型名称须为 1–80 位字母、数字或 . _ / : -')
        base_url = knowledge_service._validate_external_url(data.base_url)
    elif data.provider == 'local_multilingual':
        model = knowledge_service.LOCAL_MODEL
        base_url = ''
    else:
        model = knowledge_service.MODEL
        base_url = ''
    if data.api_key:
        knowledge_service.store_api_key(data.api_key)
    elif data.clear_api_key:
        knowledge_service.store_api_key('')
    config = {'provider': data.provider, 'model': model, 'base_url': base_url}
    setting = db.get(Setting, 'knowledge_embedding_config')
    if setting:
        setting.value = config
    else:
        db.add(Setting(key='knowledge_embedding_config', value=config))
    audit(db, user, 'knowledge.embedding_settings.update', 'knowledge_embedding_config', {
        'provider': data.provider, 'model': model, 'base_url': base_url,
        'api_key_configured': bool(knowledge_service.external_api_key()),
    })
    db.commit()
    return config | {
        'api_key_configured': bool(knowledge_service.external_api_key()),
        'model_downloaded': knowledge_service.model_downloaded(),
        'outdated_documents': knowledge_service.outdated_document_count(db),
    }


@router.post('/settings/download')
def download_knowledge_model(user=Depends(current_user)):
    admin(user, super_only=True)
    knowledge_service.download_local_model()
    return {'ok': True, 'message': '本地多语言嵌入模型已下载'}


@router.post('/settings/reindex')
def reindex_knowledge(data: KnowledgeReindexIn, user=Depends(current_user),
                      db=Depends(get_db)):
    admin(user, super_only=True)
    settings = knowledge_service.embedding_settings(db)
    if settings['provider'] == 'openai_compatible' and not data.external_consent:
        raise HTTPException(409, '重建索引会向外部嵌入服务发送知识文档，必须确认本次处理')
    count = knowledge_service.rebuild_all(db, external_consent=data.external_consent)
    audit(db, user, 'knowledge.reindex', 'knowledge_documents', {
        'document_count': count, 'provider': settings['provider'], 'model': settings['model'],
    })
    db.commit()
    return {'ok': True, 'document_count': count,
            'message': f'已重建 {count} 篇知识文档的向量索引'}


@router.get('/folders')
def list_folders(user=Depends(current_user), db=Depends(get_db)):
    admin(user)
    statement = select(KnowledgeFolder)
    if user.role != 'superadmin':
        if user.department_id is None:
            statement = statement.where(KnowledgeFolder.id == -1)
        else:
            statement = statement.where(KnowledgeFolder.department_id == user.department_id)
    return [knowledge_service.folder_data(db, folder) for folder in
            db.scalars(statement.order_by(KnowledgeFolder.name, KnowledgeFolder.id))]


@router.post('/folders', status_code=201)
def create_folder(data: KnowledgeFolderIn, user=Depends(current_user),
                  db=Depends(get_db)):
    admin(user)
    department_id = _scope_department(user, data.department_id)
    if department_id is not None and not db.get(Department, department_id):
        raise HTTPException(422, '部门不存在')
    duplicate = select(KnowledgeFolder.id).where(KnowledgeFolder.name == data.name)
    duplicate = duplicate.where(KnowledgeFolder.department_id.is_(None) if department_id is None
                                else KnowledgeFolder.department_id == department_id)
    if db.scalar(duplicate.limit(1)):
        raise HTTPException(409, '该范围内已有同名文件夹')
    folder = KnowledgeFolder(name=data.name, department_id=department_id,
                             created_by=user.id)
    db.add(folder)
    db.flush()
    audit(db, user, 'knowledge.folder.create', folder.id, {
        'name': folder.name, 'department_id': department_id,
    })
    db.commit()
    return knowledge_service.folder_data(db, folder)


@router.get('')
def list_documents(q: str = Query('', max_length=200), page: int = Query(1, ge=1),
                   page_size: int = Query(15, ge=1, le=100),
                   folder_id: int | None = Query(None, ge=1),
                   user=Depends(current_user), db=Depends(get_db)):
    admin(user)
    statement = select(KnowledgeDocument)
    if user.role != 'superadmin':
        if user.department_id is None:
            statement = statement.where(KnowledgeDocument.id == -1)
        else:
            statement = statement.where(KnowledgeDocument.department_id == user.department_id)
    if q.strip():
        escaped = q.strip().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        statement = statement.where(KnowledgeDocument.title.ilike('%' + escaped + '%', escape='\\'))
    if folder_id is not None:
        folder = db.get(KnowledgeFolder, folder_id)
        if not folder or (user.role != 'superadmin' and folder.department_id != user.department_id):
            raise HTTPException(404, '知识文件夹不存在或无权查看')
        statement = statement.where(KnowledgeDocument.id.in_(select(
            KnowledgeDocumentFolder.document_id).where(
                KnowledgeDocumentFolder.folder_id == folder_id)))
    result = page_query(db, statement.order_by(
        KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id.desc()), page, page_size)
    result['items'] = [_document_data(db, document) for document in result['items']]
    return result


@router.get('/{document_id}')
def get_document(document_id: int, user=Depends(current_user), db=Depends(get_db)):
    admin(user)
    document = db.get(KnowledgeDocument, document_id)
    if not document or not _can_manage(user, document):
        raise HTTPException(404, '知识文档不存在或无权管理')
    folder_id = db.scalar(select(KnowledgeDocumentFolder.folder_id).where(
        KnowledgeDocumentFolder.document_id == document.id
    ))
    return serialize(document, 'id title content source department_id created_at updated_at') | {
        'folder_id': folder_id,
    }


@router.post('', status_code=201)
def create_document(data: KnowledgeDocumentIn, user=Depends(current_user), db=Depends(get_db)):
    admin(user)
    department_id = _scope_department(user, data.department_id)
    if department_id is not None and not db.get(Department, department_id):
        raise HTTPException(422, '部门不存在')
    document = KnowledgeDocument(title=data.title, content=data.content, source=data.source,
                                 department_id=department_id, created_by=user.id)
    db.add(document)
    db.flush()
    knowledge_service.rebuild(db, document,
        external_consent=data.external_embedding_consent, folder_id=data.folder_id)
    db.flush()
    audit(db, user, 'knowledge.create', document.id, {
        'title': document.title, 'department_id': document.department_id,
        'folder_id': data.folder_id,
        'chunk_count': len(knowledge_service.chunks(document.content)),
    })
    db.commit()
    return _document_data(db, document)


@router.put('/{document_id}')
def update_document(document_id: int, data: KnowledgeDocumentIn,
                    user=Depends(current_user), db=Depends(get_db)):
    admin(user)
    document = db.get(KnowledgeDocument, document_id)
    if not document or not _can_manage(user, document):
        raise HTTPException(404, '知识文档不存在或无权管理')
    department_id = _scope_department(user, data.department_id)
    if department_id is not None and not db.get(Department, department_id):
        raise HTTPException(422, '部门不存在')
    before = {'title': document.title, 'source': document.source,
              'department_id': document.department_id}
    document.title = data.title
    document.content = data.content
    document.source = data.source
    document.department_id = department_id
    knowledge_service.rebuild(db, document,
        external_consent=data.external_embedding_consent, folder_id=data.folder_id)
    db.flush()
    audit(db, user, 'knowledge.update', document.id, {
        'before': before,
        'after': {'title': document.title, 'source': document.source,
                  'department_id': document.department_id, 'folder_id': data.folder_id,
                  'chunk_count': len(knowledge_service.chunks(document.content))},
    })
    db.commit()
    return _document_data(db, document)


@router.delete('/{document_id}')
def delete_document(document_id: int, user=Depends(current_user), db=Depends(get_db)):
    admin(user)
    document = db.get(KnowledgeDocument, document_id)
    if not document or not _can_manage(user, document):
        raise HTTPException(404, '知识文档不存在或无权管理')
    audit(db, user, 'knowledge.delete', document.id, {
        'title': document.title, 'department_id': document.department_id,
    })
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id))
    db.execute(delete(KnowledgeDocumentFolder).where(
        KnowledgeDocumentFolder.document_id == document_id))
    db.delete(document)
    db.commit()
    return {'ok': True}


@search_router.post('/search')
def search(data: KnowledgeSearchIn, user=Depends(current_user), db=Depends(get_db)):
    if data.customer_id is not None:
        customer = get_customer(db, user, data.customer_id)
        if customer.archived:
            raise HTTPException(409, '已归档客户不能检索知识库')
        # Customer assignment can grant CRM access across departments, but it does not
        # silently grant access to another department's knowledge documents.
        department_id = (customer.department_id if user.role == 'superadmin'
                        or customer.department_id == user.department_id
                        else user.department_id)
        if data.department_id is not None and data.department_id != department_id:
            raise HTTPException(403, '知识库部门范围必须与客户所属部门一致')
    else:
        department_id = data.department_id if data.department_id is not None else user.department_id
        if user.role != 'superadmin' and department_id != user.department_id:
            raise HTTPException(403, '只能检索当前账号可见的知识库范围')
        if department_id is not None and not db.get(Department, department_id):
            raise HTTPException(422, '部门不存在')
    items = knowledge_service.find(db, data.query, department_id=department_id,
                                   limit=data.limit,
                                   external_consent=data.external_embedding_consent)
    return {'items': items}
