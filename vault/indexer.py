#!/usr/bin/env python3
"""
Vault Indexer — chunks .md, .txt, PDF, DOCX, XLSX files and stores embeddings in Qdrant.
Excludes /private/ folder.
Run: python3 /opt/vault/indexer.py
"""

import os, hashlib, json
from pathlib import Path
from openai import OpenAI
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchValue

OPENAI_KEY = os.environ.get('OPENAI_KEY', '')
VAULT      = '/opt/vault'
COLLECTION = 'vault'
CHUNK_SIZE = 600
OVERLAP    = 100

oai    = OpenAI(api_key=OPENAI_KEY)
qdrant = QdrantClient(host=os.environ.get('QDRANT_HOST', 'localhost'), port=6333)


def ensure_collection():
    cols = [c.name for c in qdrant.get_collections().collections]
    if COLLECTION not in cols:
        qdrant.create_collection(COLLECTION, vectors_config=VectorParams(size=1536, distance=Distance.COSINE))
        print(f'Collection "{COLLECTION}" created')


def read_file(path: Path) -> str:
    ext = path.suffix.lower()
    try:
        if ext in ('.md', '.txt'):
            return path.read_text(encoding='utf-8', errors='ignore')

        elif ext == '.pdf':
            import PyPDF2
            text = ''
            with open(path, 'rb') as f:
                reader = PyPDF2.PdfReader(f)
                for page in reader.pages:
                    text += (page.extract_text() or '') + '\n'
            return text

        elif ext == '.docx':
            from docx import Document
            doc = Document(str(path))
            return '\n'.join(p.text for p in doc.paragraphs)

        elif ext in ('.xlsx', '.xls'):
            import openpyxl
            wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
            text = ''
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                text += f'## Sheet: {sheet_name}\n'
                for row in ws.iter_rows(values_only=True):
                    row_text = ' | '.join(str(c) if c is not None else '' for c in row)
                    if row_text.strip(' |'):
                        text += row_text + '\n'
            return text

    except Exception as e:
        print(f'  Read error {path.name}: {e}')
    return ''


def chunk_text(text: str, source: str) -> list[dict]:
    chunks = []
    text = text.strip()
    if not text:
        return chunks
    start = 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        chunk = text[start:end].strip()
        if chunk:
            chunks.append({'text': chunk, 'source': source})
        start += CHUNK_SIZE - OVERLAP
    return chunks


def embed(texts: list[str]) -> list[list[float]]:
    resp = oai.embeddings.create(model='text-embedding-3-small', input=texts)
    return [r.embedding for r in resp.data]


def file_id(path: Path) -> str:
    return hashlib.md5(str(path).encode()).hexdigest()


def index_file(path: Path):
    rel = path.relative_to(VAULT)
    if 'private' in rel.parts:
        return

    print(f'  Indexing: {rel}')
    text = read_file(path)
    if not text.strip():
        print(f'    Empty, skipped')
        return

    chunks = chunk_text(text, str(rel))
    if not chunks:
        return

    fid = file_id(path)
    try:
        qdrant.delete(COLLECTION, points_selector=Filter(must=[
            FieldCondition(key='file_id', match=MatchValue(value=fid))
        ]))
    except Exception:
        pass

    batch_size = 20
    points = []
    for i in range(0, len(chunks), batch_size):
        batch = chunks[i:i+batch_size]
        vectors = embed([c['text'] for c in batch])
        for j, (chunk, vec) in enumerate(zip(batch, vectors)):
            uid = int(hashlib.md5(f'{fid}_{i+j}'.encode()).hexdigest()[:8], 16)
            points.append(PointStruct(
                id=uid,
                vector=vec,
                payload={'text': chunk['text'], 'source': chunk['source'], 'file_id': fid}
            ))

    qdrant.upsert(COLLECTION, points=points)
    print(f'    {len(points)} chunks indexed')


def main():
    ensure_collection()
    vault = Path(VAULT)
    extensions = {'.md', '.txt', '.pdf', '.docx', '.xlsx', '.xls'}
    files = [p for p in vault.rglob('*')
             if p.is_file() and p.suffix.lower() in extensions and 'private' not in p.parts]

    print(f'Found {len(files)} file(s) to index')
    for f in files:
        index_file(f)
    print('Done.')


if __name__ == '__main__':
    main()
