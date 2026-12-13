from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, func, select

from ..auth import admin, current_user, get_customer, audit
from ..db import get_db
from ..models import Department, KnowledgeChunk, KnowledgeDocument
from ..schemas import KnowledgeDocumentIn, KnowledgeSearchIn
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
    return serialize(document, 'id title source department_id created_by created_at updated_at') | {
        'chunk_count': count, 'active': True,
    }


@router.get('')
def list_documents(q: str = Query('', max_length=200), page: int = Query(1, ge=1),
                   page_size: int = Query(15, ge=1, le=100),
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
    result = page_query(db, statement.order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id.desc()), page, page_size)
    result['items'] = [_document_data(db, document) for document in result['items']]
    return result


@router.get('/{document_id}')
def get_document(document_id: int, user=Depends(current_user), db=Depends(get_db)):
    admin(user)
    document = db.get(KnowledgeDocument, document_id)
    if not document or not _can_manage(user, document):
        raise HTTPException(404, '知识文档不存在或无权管理')
    return serialize(document, 'id title content source department_id created_at updated_at')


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
    knowledge_service.rebuild(db, document)
    db.flush()
    audit(db, user, 'knowledge.create', document.id, {
        'title': document.title, 'department_id': document.department_id,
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
    knowledge_service.rebuild(db, document)
    db.flush()
    audit(db, user, 'knowledge.update', document.id, {
        'before': before,
        'after': {'title': document.title, 'source': document.source,
                  'department_id': document.department_id,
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
                                   limit=data.limit)
    return {'items': items}
