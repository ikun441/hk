"""Small, local vector retrieval for CRM knowledge documents.

Vectors are deterministic signed character n-gram hashes (plus English tokens), so
indexing requires no model download and never sends documents to a third party.
"""
import hashlib
import math
import re

from sqlalchemy import or_, select

from ..models import KnowledgeChunk, KnowledgeDocument

DIMENSIONS = 8192
MODEL = 'char-ngram-hash-v2-sparse'
MAX_CHUNK = 900
CHUNK_OVERLAP = 120
MIN_SIMILARITY = 0.08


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
    vector = {}
    for feature in _features(text):
        digest = hashlib.blake2b(feature.encode('utf-8'), digest_size=8).digest()
        value = int.from_bytes(digest, 'big')
        index = str(value % DIMENSIONS)
        vector[index] = vector.get(index, 0.0) + (1.0 if (value >> 9) & 1 else -1.0)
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


def rebuild(db, document):
    db.execute(
        KnowledgeChunk.__table__.delete().where(KnowledgeChunk.document_id == document.id)
    )
    for ordinal, content in enumerate(chunks(document.content)):
        db.add(KnowledgeChunk(document_id=document.id, ordinal=ordinal, content=content,
                              embedding=embed(content), embedding_model=MODEL))


def find(db, query, department_id=None, limit=5):
    query_vector = embed(query)
    statement = select(KnowledgeChunk, KnowledgeDocument).join(
        KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id
    ).where(KnowledgeChunk.embedding_model == MODEL)
    if department_id is None:
        statement = statement.where(KnowledgeDocument.department_id.is_(None))
    else:
        statement = statement.where(or_(
            KnowledgeDocument.department_id.is_(None),
            KnowledgeDocument.department_id == department_id,
        ))
    # SQLite MVP: exact cosine over the small local corpus. A vector extension can replace
    # this scan when the deployment grows; the ACL predicate is applied before scoring.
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

