"""Knowledge chunking and vector retrieval with local and OpenAI-compatible embeddings."""
import hashlib
import json
import math
import os
import re
import stat
import tempfile
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import func, or_, select

from ..core import DATA, ROOT
from ..models import (KnowledgeChunk, KnowledgeDocument, KnowledgeDocumentFolder,
                     KnowledgeFolder, Setting)

DIMENSIONS = 8192
MODEL = 'char-ngram-hash-v2-sparse'
LOCAL_MODEL = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
LOCAL_MODEL_KEY = f'fastembed:{LOCAL_MODEL}'
MAX_CHUNK = 900
CHUNK_OVERLAP = 120
MIN_SIMILARITY = 0.08
MODEL_CACHE_DIR = DATA / 'embedding-models'
EXTERNAL_KEY_NAME = 'KNOWLEDGE_EMBEDDING_API_KEY'


def embedding_settings(db):
    setting = db.get(Setting, 'knowledge_embedding_config')
    saved = setting.value if setting and isinstance(setting.value, dict) else {}
    provider = saved.get('provider', 'hash')
    model = saved.get('model') or (LOCAL_MODEL if provider == 'local_multilingual' else MODEL)
    base_url = saved.get('base_url', '')
    return {'provider': provider, 'model': model, 'base_url': base_url}


def external_api_key():
    return os.getenv(EXTERNAL_KEY_NAME, '')


def model_key(settings):
    if settings['provider'] == 'hash':
        return MODEL
    if settings['provider'] == 'local_multilingual':
        return LOCAL_MODEL_KEY
    return f"openai:{settings['model']}"


def model_downloaded():
    if not MODEL_CACHE_DIR.exists():
        return False
    return any(path.is_file() and path.suffix == '.onnx'
               for path in MODEL_CACHE_DIR.rglob('*.onnx'))


def _features(text):
    text = text.casefold()
    features = []
    for run in re.findall(r'[\u3400-\u9fff]+', text):
        for i in range(len(run)):
            for size in (2, 3, 4):
                if i + size <= len(run):
                    features.append(run[i:i + size])
    features.extend(re.findall(r'[a-z0-9_]{2,}', text))
    return features


def embed(text):
    """The built-in signed character n-gram encoder."""
    vector = {}
    for feature in _features(text):
        digest = hashlib.blake2b(feature.encode('utf-8'), digest_size=8).digest()
        value = int.from_bytes(digest, 'big')
        index = str(value % DIMENSIONS)
        vector[index] = vector.get(index, 0.0) + (1.0 if (value >> 9) & 1 else -1.0)
    return _normalize(vector)


def _normalize(vector):
    norm = math.sqrt(sum(v * v for v in vector.values()))
    return {index: value / norm for index, value in vector.items()} if norm else vector


def chunks(text):
    text = text.strip()
    result = []
    start = 0
    while start < len(text):
        end = min(start + MAX_CHUNK, len(text))
        if end < len(text):
            boundary = max(text.rfind('\n', start, end), text.rfind('。', start, end), text.rfind('\n\n', start, end))
            if boundary > start + MAX_CHUNK // 2:
                end = boundary + 1
        part = text[start:end].strip()
        if part:
            result.append(part)
        if end >= len(text):
            break
        start = max(start + 1, end - CHUNK_OVERLAP)
    return result


def _validate_external_url(base_url):
    parsed = urlsplit(base_url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise HTTPException(422, '外部嵌入服务 Base URL 必须是无凭据的 HTTPS 地址')
    return base_url.rstrip('/')


@lru_cache(maxsize=1)
def _local_multilingual_embedder():
    from fastembed import TextEmbedding
    return TextEmbedding(model_name=LOCAL_MODEL, cache_dir=str(MODEL_CACHE_DIR))


def _local_multilingual(texts):
    if not model_downloaded():
        raise HTTPException(409, '本地多语言嵌入模型尚未下载，请先下载模型')
    try:
        embedder = _local_multilingual_embedder()
        return [_normalize({str(i): float(value) for i, value in enumerate(vector)})
                for vector in embedder.embed(texts)]
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, '本地嵌入模型加载或推理失败') from None


def _external(texts, settings):
    api_key = external_api_key()
    if not api_key:
        raise HTTPException(503, '尚未配置外部嵌入服务 API Key')
    base_url = _validate_external_url(settings['base_url'])
    vectors = []
    try:
        with httpx.Client(timeout=httpx.Timeout(60, connect=10), follow_redirects=False) as client:
            for offset in range(0, len(texts), 64):
                batch = texts[offset:offset + 64]
                response = client.post(base_url + '/embeddings',
                    headers={'Authorization': 'Bearer ' + api_key},
                    json={'model': settings['model'], 'input': batch})
                response.raise_for_status()
                rows = response.json()['data']
                if len(rows) != len(batch):
                    raise ValueError('embedding count mismatch')
                rows = sorted(rows, key=lambda row: row['index'])
                for row in rows:
                    raw = row['embedding']
                    vector = {str(i): float(value) for i, value in enumerate(raw)}
                    if not vector or not all(math.isfinite(value) for value in vector.values()):
                        raise ValueError('invalid embedding')
                    vectors.append(_normalize(vector))
    except httpx.HTTPError:
        raise HTTPException(502, '外部嵌入服务请求失败，请检查地址、模型和服务状态') from None
    except (ValueError, KeyError, TypeError, IndexError):
        raise HTTPException(502, '外部嵌入服务返回了无效向量') from None
    return vectors


def embed_many(texts, settings, *, is_query=False, external_consent=False):
    if not texts:
        return []
    provider = settings['provider']
    if provider == 'hash':
        return [embed(text) for text in texts]
    if provider == 'local_multilingual':
        return _local_multilingual(texts)
    if provider == 'openai_compatible':
        if not external_consent:
            raise HTTPException(409, '使用外部嵌入模型前必须确认本次外部文本处理')
        return _external(texts, settings)
    raise HTTPException(503, '知识库嵌入模型配置无效')


def _folder_for_document(db, folder_id, department_id):
    if folder_id is None:
        return None
    folder = db.get(KnowledgeFolder, folder_id)
    if not folder or folder.department_id != department_id:
        raise HTTPException(422, '所选文件夹不存在或资料范围不匹配')
    return folder


def rebuild(db, document, external_consent=False, folder_id=None):
    settings = embedding_settings(db)
    _folder_for_document(db, folder_id, document.department_id)
    content_chunks = chunks(document.content)
    vectors = embed_many(content_chunks, settings, external_consent=external_consent)
    db.execute(KnowledgeChunk.__table__.delete().where(
        KnowledgeChunk.document_id == document.id
    ))
    db.execute(KnowledgeDocumentFolder.__table__.delete().where(
        KnowledgeDocumentFolder.document_id == document.id
    ))
    if folder_id is not None:
        db.add(KnowledgeDocumentFolder(document_id=document.id, folder_id=folder_id))
    key = model_key(settings)
    for ordinal, (content, vector) in enumerate(zip(content_chunks, vectors)):
        db.add(KnowledgeChunk(document_id=document.id, ordinal=ordinal, content=content,
                              embedding=vector, embedding_model=key))


def rebuild_all(db, external_consent=False):
    settings = embedding_settings(db)
    documents = list(db.scalars(select(KnowledgeDocument).order_by(KnowledgeDocument.id)))
    prepared = []
    for document in documents:
        content_chunks = chunks(document.content)
        vectors = embed_many(content_chunks, settings, external_consent=external_consent)
        prepared.append((document, content_chunks, vectors))
    # Only replace the current indexes after every document has embedded successfully.
    for document, content_chunks, vectors in prepared:
        db.execute(KnowledgeChunk.__table__.delete().where(
            KnowledgeChunk.document_id == document.id
        ))
        for ordinal, (content, vector) in enumerate(zip(content_chunks, vectors)):
            db.add(KnowledgeChunk(document_id=document.id, ordinal=ordinal, content=content,
                                  embedding=vector, embedding_model=model_key(settings)))
    return len(documents)


def find(db, query, department_id=None, limit=5, external_consent=False):
    settings = embedding_settings(db)
    query_vector = embed_many([query], settings, is_query=True,
                              external_consent=external_consent)[0]
    statement = select(KnowledgeChunk, KnowledgeDocument).join(
        KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id
    ).where(KnowledgeChunk.embedding_model == model_key(settings))
    if department_id is None:
        statement = statement.where(KnowledgeDocument.department_id.is_(None))
    else:
        statement = statement.where(or_(
            KnowledgeDocument.department_id.is_(None),
            KnowledgeDocument.department_id == department_id,
        ))
    # Scope predicates apply before scoring so inaccessible chunks never enter ranking.
    ranked = []
    for chunk, document in db.execute(statement):
        vector = chunk.embedding
        similarity = sum(value * vector.get(index, 0.0)
                         for index, value in query_vector.items())
        if similarity >= MIN_SIMILARITY:
            ranked.append((similarity, chunk, document))
    ranked.sort(key=lambda item: (-item[0], item[2].id, item[1].ordinal))
    return [
        {'document_id': doc.id, 'chunk_id': chunk.id, 'title': doc.title,
         'source': doc.source, 'excerpt': chunk.content[:1200], 'similarity': round(score, 6)}
        for score, chunk, doc in ranked[:limit]
    ]


def outdated_document_count(db):
    settings = embedding_settings(db)
    current_ids = select(KnowledgeChunk.document_id).where(
        KnowledgeChunk.embedding_model == model_key(settings)
    ).distinct()
    return db.scalar(select(func.count()).select_from(
        KnowledgeDocument).where(~KnowledgeDocument.id.in_(current_ids))) or 0


def store_api_key(value):
    """Atomically persist only this credential while preserving the rest of .env."""
    env_path = ROOT / '.env'
    try:
        existing = env_path.read_text(encoding='utf-8') if env_path.exists() else ''
        lines = [line for line in existing.splitlines()
                 if not line.lstrip().startswith(EXTERNAL_KEY_NAME + '=')]
        if value:
            lines.append(f'{EXTERNAL_KEY_NAME}={json.dumps(value)}')
        content = '\n'.join(lines) + ('\n' if lines else '')
        fd, temp_name = tempfile.mkstemp(prefix='.env.', dir=ROOT)
        try:
            os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
            with os.fdopen(fd, 'w', encoding='utf-8') as target:
                target.write(content)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temp_name, env_path)
            os.chmod(env_path, stat.S_IRUSR | stat.S_IWUSR)
        except Exception:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
            raise
    except OSError:
        raise HTTPException(500, '无法安全保存嵌入模型密钥，请检查服务目录权限') from None
    if value:
        os.environ[EXTERNAL_KEY_NAME] = value
    else:
        os.environ.pop(EXTERNAL_KEY_NAME, None)


def download_local_model():
    try:
        MODEL_CACHE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(MODEL_CACHE_DIR, 0o700)
        _local_multilingual_embedder()
        if not model_downloaded():
            raise RuntimeError('model files missing after download')
    except Exception:
        raise HTTPException(502, '本地多语言嵌入模型下载失败，请检查服务器网络后重试') from None


def folder_data(db, folder):
    count = db.scalar(select(func.count()).select_from(
        KnowledgeDocumentFolder).where(KnowledgeDocumentFolder.folder_id == folder.id)) or 0
    return {'id': folder.id, 'name': folder.name, 'department_id': folder.department_id,
            'document_count': count, 'created_at': folder.created_at,
            'updated_at': folder.updated_at}
