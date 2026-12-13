from fastapi import APIRouter, Depends

from ..auth import audit, current_user
from ..db import get_db
from ..schemas import AIChatIn
from ..services import chat_service

router = APIRouter(prefix='/api/ai', tags=['只读 AI 对话'])


@router.get('/chat/context')
def context(user=Depends(current_user), db=Depends(get_db)):
    return chat_service.context(db, user)


@router.post('/chat')
def chat(data: AIChatIn, user=Depends(current_user), db=Depends(get_db)):
    response = chat_service.chat(db, user, data)
    # The conversation and retrieved text are not persisted. Only operation metadata
    # is recorded; the query service has no write tools or general SQL interface.
    audit(db, user, 'ai.chat.read', data.customer_id or 'authorized_scope', {
        'mode': response['mode'], 'result_count': response['result_count'],
        'external_consent': data.external_consent,
    })
    db.commit()
    return response
