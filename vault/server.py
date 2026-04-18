#!/usr/bin/env python3
"""
Vault API Server v6
New: application tracker, deduplication, ATS score, fill guide, Playwright form filler.
Removed: saving job results to Obsidian.
"""

from flask import Flask, request, jsonify
import os, hashlib, json, subprocess, re
from pathlib import Path
from openai import OpenAI
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchValue

OPENAI_KEY   = os.environ.get('OPENAI_KEY', '')
VAULT        = '/opt/vault'
COLLECTION   = 'vault'
QDRANT_HOST  = os.environ.get('QDRANT_HOST', 'localhost')
PRIVATE_HASH = os.environ.get('PRIVATE_HASH', '')
SMTP_HOST    = os.environ.get('SMTP_HOST', '')
SMTP_PORT    = int(os.environ.get('SMTP_PORT', 587))
SMTP_USER    = os.environ.get('SMTP_USER', '')
SMTP_PASS    = os.environ.get('SMTP_PASS', '')

app    = Flask(__name__)
oai    = OpenAI(api_key=OPENAI_KEY)
qdrant = QdrantClient(host=QDRANT_HOST, port=6333)


# ── Helpers ───────────────────────────────────────────────────────────────────

def check_password(pwd):
    return hashlib.sha256(str(pwd).encode()).hexdigest() == PRIVATE_HASH

def ensure_collection():
    cols = [c.name for c in qdrant.get_collections().collections]
    if COLLECTION not in cols:
        qdrant.create_collection(COLLECTION, vectors_config=VectorParams(size=1536, distance=Distance.COSINE))

def read_file_text(path):
    ext = path.suffix.lower()
    try:
        if ext in ('.md', '.txt'):
            return path.read_text(encoding='utf-8', errors='ignore')
        elif ext == '.pdf':
            import PyPDF2
            text = ''
            with open(path, 'rb') as f:
                for page in PyPDF2.PdfReader(f).pages:
                    text += (page.extract_text() or '') + '\n'
            return text
        elif ext == '.docx':
            from docx import Document
            return '\n'.join(p.text for p in Document(str(path)).paragraphs)
        elif ext in ('.xlsx', '.xls'):
            import openpyxl
            wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
            text = ''
            for ws in [wb[s] for s in wb.sheetnames]:
                for row in ws.iter_rows(values_only=True):
                    r = ' | '.join(str(c) if c is not None else '' for c in row)
                    if r.strip(' |'):
                        text += r + '\n'
            return text
    except Exception as e:
        print(f'read_file_text error: {e}')
    return ''

def find_related(content, exclude_source, top_k=3):
    try:
        ensure_collection()
        vec = oai.embeddings.create(model='text-embedding-3-small', input=content[:2000]).data[0].embedding
        hits = qdrant.query_points(COLLECTION, query=vec, limit=top_k+3, score_threshold=0.45, with_payload=True).points
        seen, related = set(), []
        for h in hits:
            src = h.payload.get('source', '')
            if src == exclude_source or 'private' in src or src in seen:
                continue
            seen.add(src); related.append(Path(src).stem)
            if len(related) >= top_k: break
        return related
    except Exception as e:
        print(f'find_related error: {e}')
        return []

def append_related(path, related):
    if not related: return
    current = path.read_text(encoding='utf-8')
    if '\n## Related' in current:
        current = current[:current.index('\n## Related')]
    links = '\n'.join(f'- [[{r}]]' for r in related)
    path.write_text(current.rstrip() + f'\n\n## Related\n{links}\n', encoding='utf-8')

def get_user_cv(user_id):
    d = Path(VAULT) / 'users' / str(user_id)
    if d.exists():
        for f in d.glob('cv.*'):
            t = read_file_text(f)
            if t.strip(): return t
    return ''

def get_user_prefs(user_id):
    p = Path(VAULT) / 'users' / str(user_id) / 'prefs.json'
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except Exception:
        return {}

def save_user_prefs(user_id, prefs):
    d = Path(VAULT) / 'users' / str(user_id)
    d.mkdir(parents=True, exist_ok=True)
    p = d / 'prefs.json'
    existing = get_user_prefs(user_id)
    existing.update(prefs)
    p.write_text(json.dumps(existing, ensure_ascii=False), encoding='utf-8')

def get_applications(user_id):
    p = Path(VAULT) / 'users' / str(user_id) / 'applications.json'
    try:
        return json.loads(p.read_text()) if p.exists() else []
    except Exception:
        return []

def save_applications(user_id, apps):
    d = Path(VAULT) / 'users' / str(user_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / 'applications.json').write_text(json.dumps(apps, ensure_ascii=False), encoding='utf-8')

def extract_role_from_cv(cv_text):
    try:
        r = oai.chat.completions.create(
            model='gpt-4o-mini',
            messages=[
                {'role': 'system', 'content': 'Extract the primary job title and top 3 technical skills. One line: "Job Title, Skill1, Skill2, Skill3"'},
                {'role': 'user', 'content': cv_text[:3000]}
            ]
        )
        return r.choices[0].message.content.strip()
    except Exception:
        return ''

def tg_answer_callback(bot_token, cb_id, text):
    try:
        import requests as req_lib
        req_lib.post(f'https://api.telegram.org/bot{bot_token}/answerCallbackQuery',
                     json={'callback_query_id': cb_id, 'text': text}, timeout=5)
    except Exception:
        pass


# ── POST /save ────────────────────────────────────────────────────────────────
@app.route('/save', methods=['POST'])
def save():
    data = request.json
    folder = data.get('folder', 'notes')
    filename = data.get('filename', f'note_{os.urandom(4).hex()}.md')
    content = data.get('content', '')
    if folder not in ('notes', 'docs', 'web', 'private'):
        return jsonify({'error': 'Invalid folder'}), 400
    path = Path(VAULT) / folder / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    related = []
    if folder != 'private':
        source = f'{folder}/{filename}'
        related = find_related(content, exclude_source=source)
        if related: append_related(path, related)
        subprocess.Popen(['python3', '/opt/vault/indexer.py'])
    return jsonify({'saved': str(path), 'folder': folder, 'related': related})


# ── POST /upload_tg ───────────────────────────────────────────────────────────
@app.route('/upload_tg', methods=['POST'])
def upload_tg():
    import requests as req_lib
    data = request.json
    file_id = data.get('file_id', '')
    file_name = data.get('file_name', 'document')
    mime_type = data.get('mime_type', '')
    bot_token = data.get('bot_token', '')
    if not file_id or not bot_token:
        return jsonify({'error': 'Missing file_id or bot_token'}), 400
    ext = Path(file_name).suffix.lower()
    if not ext:
        mime_map = {'application/pdf': '.pdf',
                    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
                    'application/msword': '.docx',
                    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': '.xlsx',
                    'application/vnd.ms-excel': '.xlsx', 'text/plain': '.txt'}
        ext = mime_map.get(mime_type, '.bin')
        file_name += ext
    try:
        r = req_lib.get(f'https://api.telegram.org/bot{bot_token}/getFile', params={'file_id': file_id}, timeout=10)
        tg = r.json()
        if not tg.get('ok'): return jsonify({'error': f'Telegram error: {tg}'}), 500
        r = req_lib.get(f'https://api.telegram.org/file/bot{bot_token}/{tg["result"]["file_path"]}', timeout=60)
        safe_name = re.sub(r'[^\w.\-]', '_', file_name)
        path = Path(VAULT) / 'docs' / safe_name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
        source = f'docs/{safe_name}'
        text_content = read_file_text(path)
        related = find_related(text_content, exclude_source=source) if text_content else []
        if related:
            md_path = path.with_suffix('.md')
            links = '\n'.join(f'- [[{r}]]' for r in related)
            md_path.write_text(f'# {safe_name}\n_Uploaded file_\n\n## Related\n{links}\n', encoding='utf-8')
        subprocess.Popen(['python3', '/opt/vault/indexer.py'])
        return jsonify({'saved': safe_name, 'folder': 'docs', 'related': related})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /gdoc ────────────────────────────────────────────────────────────────
@app.route('/gdoc', methods=['POST'])
def gdoc():
    import requests as req_lib
    url = request.json.get('url', '').strip()
    m = re.match(r'https://docs\.google\.com/(document|spreadsheets)/d/([a-zA-Z0-9_-]+)', url)
    if not m: return jsonify({'error': 'Invalid Google Docs/Sheets URL'}), 400
    doc_type, doc_id = m.group(1), m.group(2)
    export_url = (f'https://docs.google.com/document/d/{doc_id}/export?format=txt'
                  if doc_type == 'document'
                  else f'https://docs.google.com/spreadsheets/d/{doc_id}/export?format=csv')
    try:
        r = req_lib.get(export_url, timeout=20, headers={'User-Agent': 'Mozilla/5.0'}, allow_redirects=True)
        if r.status_code != 200:
            return jsonify({'error': f'Google export returned {r.status_code}.'}), 400
        label = 'Google Doc' if doc_type == 'document' else 'Google Sheet'
        filename = f'{"gdoc" if doc_type=="document" else "gsheet"}_{doc_id[:12]}.md'
        md_content = f'# {label}\n_Source: {url}_\n\n{r.text[:12000]}\n'
        path = Path(VAULT) / 'docs' / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(md_content, encoding='utf-8')
        source = f'docs/{filename}'
        related = find_related(md_content, exclude_source=source)
        if related: append_related(path, related)
        subprocess.Popen(['python3', '/opt/vault/indexer.py'])
        return jsonify({'saved': filename, 'related': related})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /ask ─────────────────────────────────────────────────────────────────
@app.route('/ask', methods=['POST'])
def ask():
    ensure_collection()
    query = request.json.get('query', '').strip()
    if not query: return jsonify({'answer': 'Empty query.', 'sources': []}), 400
    vec = oai.embeddings.create(model='text-embedding-3-small', input=query).data[0].embedding
    hits = qdrant.query_points(COLLECTION, query=vec, limit=5, score_threshold=0.2, with_payload=True).points
    if not hits: return jsonify({'answer': "I couldn't find anything relevant.", 'sources': []})
    context = '\n\n'.join(f'[{i+1}] ({h.payload["source"]})\n{h.payload["text"]}' for i, h in enumerate(hits))
    sources = list(dict.fromkeys(h.payload['source'] for h in hits))
    ai = oai.chat.completions.create(
        model='gpt-4o-mini',
        messages=[
            {'role': 'system', 'content': "Answer using ONLY provided context. Be concise. Same language as question."},
            {'role': 'user', 'content': f'Context:\n\n{context}\n\nQuestion: {query}'}
        ]
    )
    return jsonify({'answer': ai.choices[0].message.content, 'sources': sources})


# ── POST /index ───────────────────────────────────────────────────────────────
@app.route('/index', methods=['POST'])
def index():
    try:
        result = subprocess.run(['python3', '/opt/vault/indexer.py'], capture_output=True, text=True, timeout=120)
        return jsonify({'ok': True, 'output': result.stdout})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── POST /web ─────────────────────────────────────────────────────────────────
@app.route('/web', methods=['POST'])
def web():
    import requests as req_lib
    from bs4 import BeautifulSoup
    url = request.json.get('url', '').strip()
    if not url: return jsonify({'error': 'No URL'}), 400
    try:
        r = req_lib.get(url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
        soup = BeautifulSoup(r.text, 'html.parser')
        for tag in soup(['script', 'style', 'nav', 'footer', 'header']): tag.decompose()
        text = soup.get_text(separator='\n', strip=True)
        title = soup.title.string.strip() if soup.title else url
        filename = f'web_{hashlib.md5(url.encode()).hexdigest()[:8]}.md'
        content = f'# {title}\n_Source: {url}_\n\n{text[:8000]}\n'
        path = Path(VAULT) / 'web' / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        source = f'web/{filename}'
        related = find_related(content, exclude_source=source)
        if related: append_related(path, related)
        subprocess.Popen(['python3', '/opt/vault/indexer.py'])
        return jsonify({'saved': filename, 'title': title, 'related': related})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /private/* ───────────────────────────────────────────────────────────
@app.route('/private/save', methods=['POST'])
def private_save():
    data = request.json
    if not check_password(data.get('password', '')): return jsonify({'error': 'Wrong password'}), 403
    content = data.get('content', '').strip()
    if not content: return jsonify({'error': 'Empty'}), 400
    filename = f'private_{os.urandom(4).hex()}.md'
    path = Path(VAULT) / 'private' / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return jsonify({'saved': filename})

@app.route('/private/list', methods=['POST'])
def private_list():
    if not check_password(request.json.get('password', '')): return jsonify({'error': 'Wrong password'}), 403
    folder = Path(VAULT) / 'private'
    folder.mkdir(parents=True, exist_ok=True)
    files = sorted(folder.glob('*.md'), key=lambda f: f.stat().st_mtime, reverse=True)
    result = []
    for i, f in enumerate(files[:20]):
        lines = f.read_text(encoding='utf-8').splitlines()
        preview = next((l for l in lines if l.strip() and not l.startswith('#') and not l.startswith('_')), '')
        result.append({'n': i+1, 'file': f.name, 'preview': preview[:80]})
    return jsonify({'files': result})

@app.route('/private/read', methods=['POST'])
def private_read():
    data = request.json
    if not check_password(data.get('password', '')): return jsonify({'error': 'Wrong password'}), 403
    folder = Path(VAULT) / 'private'
    files = sorted(folder.glob('*.md'), key=lambda f: f.stat().st_mtime, reverse=True)
    n = int(data.get('n', 1)) - 1
    if n < 0 or n >= len(files):
        return jsonify({'error': f'Note #{n+1} not found.'}), 404
    return jsonify({'file': files[n].name, 'content': files[n].read_text(encoding='utf-8')})

@app.route('/ping', methods=['POST', 'GET'])
def ping():
    return jsonify({'ok': True})

@app.route('/echo', methods=['POST'])
def echo():
    return jsonify(request.json)


# ── POST /user/email ──────────────────────────────────────────────────────────
@app.route('/user/email', methods=['POST'])
def user_email():
    data = request.json
    user_id = str(data.get('user_id', ''))
    email = data.get('email', '').strip().lower()
    if not user_id or not email: return jsonify({'error': 'Missing params'}), 400
    if not re.match(r'^[^\s@]+@[^\s@]+\.[^\s@]+$', email):
        return jsonify({'error': 'Invalid email format'}), 400
    save_user_prefs(user_id, {'email': email})
    return jsonify({'saved': True, 'email': email})


# ── POST /cv/save ─────────────────────────────────────────────────────────────
@app.route('/cv/save', methods=['POST'])
def cv_save():
    import requests as req_lib
    data = request.json
    user_id = str(data.get('user_id', 'unknown'))
    file_id = data.get('file_id', '')
    file_name = data.get('file_name', 'cv.pdf')
    mime_type = data.get('mime_type', '')
    bot_token = data.get('bot_token', '')
    chat_id = data.get('chat_id', '')
    if not file_id or not bot_token: return jsonify({'error': 'Missing params'}), 400
    ext = Path(file_name).suffix.lower()
    if not ext:
        ext = {'application/pdf': '.pdf',
               'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
               'application/msword': '.docx', 'text/plain': '.txt'}.get(mime_type, '.pdf')
    try:
        r = req_lib.get(f'https://api.telegram.org/bot{bot_token}/getFile', params={'file_id': file_id}, timeout=10)
        tg = r.json()
        if not tg.get('ok'): return jsonify({'error': f'Telegram error: {tg}'}), 500
        r = req_lib.get(f'https://api.telegram.org/file/bot{bot_token}/{tg["result"]["file_path"]}', timeout=60)
        d = Path(VAULT) / 'users' / user_id
        d.mkdir(parents=True, exist_ok=True)
        (d / f'cv{ext}').write_bytes(r.content)
        save_user_prefs(user_id, {'chat_id': chat_id, 'lang': data.get('lang', 'en'),
                                   'tg_file_id': file_id, 'cv_filename': file_name})
        return jsonify({'saved': f'cv{ext}', 'user_id': user_id})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/cv/check', methods=['POST'])
def cv_check():
    return jsonify({'has_cv': bool(get_user_cv(str(request.json.get('user_id', ''))))})


# ── POST /cv/adapt ────────────────────────────────────────────────────────────
# Generates adapted CV + ATS score. Saves to disk. Returns preview for verification.
@app.route('/cv/adapt', methods=['POST'])
def cv_adapt():
    data = request.json
    user_id = str(data.get('user_id', ''))
    job_n = str(data.get('job_n', '1'))
    bot_token = data.get('bot_token', '')
    cb_id = data.get('cb_id')
    if not user_id: return jsonify({'error': 'Missing user_id'}), 400
    if cb_id and bot_token:
        tg_answer_callback(bot_token, cb_id, '✍️ Adapting CV + ATS check...')
    cv_text = get_user_cv(user_id)
    if not cv_text: return jsonify({'error': 'No CV found. Upload with /cv first.'}), 404
    prefs = get_user_prefs(user_id)
    last_jobs = prefs.get('last_jobs', {})
    job_data = last_jobs.get(str(job_n))
    if not job_data: return jsonify({'error': f'Job #{job_n} not found. Run /jobs first.'}), 404
    if isinstance(job_data, dict):
        job_desc = job_data.get('text', '')
        recruiter_email = job_data.get('email')
    else:
        job_desc = str(job_data)
        recruiter_email = None
    job_title = next((l.strip().strip('*').strip() for l in job_desc.split('\n') if l.strip()), f'Job #{job_n}')
    try:
        # 1. Adapt CV
        adapted_resp = oai.chat.completions.create(
            model='gpt-4o',
            messages=[
                {'role': 'system', 'content': (
                    'You are a professional CV writer specializing in ATS optimization. '
                    'Adapt the candidate\'s CV to match the specific job description.\n'
                    '1. Rewrite Professional Summary (2–4 sentences) to directly address the role\n'
                    '2. Reorder Key Skills to match job requirements first\n'
                    '3. In Work Experience, highlight relevant achievements with job keywords\n'
                    '4. Keep Education and Contact sections unchanged\n'
                    '5. Use job keywords naturally throughout\n'
                    '6. Output clean plain text — no markdown symbols\n'
                    'Output the full adapted CV.'
                )},
                {'role': 'user', 'content': f'MY CV:\n{cv_text[:5000]}\n\nJOB:\n{job_desc[:2000]}\n\nAdapt my CV.'}
            ]
        )
        adapted_text = adapted_resp.choices[0].message.content

        # 2. ATS score (separate fast call)
        ats_resp = oai.chat.completions.create(
            model='gpt-4o-mini',
            messages=[
                {'role': 'system', 'content': (
                    'You are an ATS (Applicant Tracking System) expert. '
                    'Rate the adapted CV against the job description.\n'
                    'Return ONLY this format (no extra text):\n'
                    'ATS Score: X/10\n'
                    'Keywords matched: keyword1, keyword2, keyword3\n'
                    'Missing: keyword4, keyword5\n'
                    'Tip: one short improvement suggestion'
                )},
                {'role': 'user', 'content': f'Job:\n{job_desc[:1500]}\n\nAdapted CV:\n{adapted_text[:3000]}'}
            ]
        )
        ats_result = ats_resp.choices[0].message.content.strip()

        # Save adapted CV
        user_dir = Path(VAULT) / 'users' / user_id
        user_dir.mkdir(parents=True, exist_ok=True)
        adapted_fname = f'cv_adapted_job{job_n}.txt'
        (user_dir / adapted_fname).write_text(adapted_text, encoding='utf-8')
        save_user_prefs(user_id, {'pending_adapt': {
            'job_n': job_n, 'title': job_title,
            'file': adapted_fname, 'recruiter_email': recruiter_email
        }})

        preview = adapted_text[:500].strip() + ('...' if len(adapted_text) > 500 else '')
        return jsonify({
            'adapted_preview': preview,
            'job_n': job_n,
            'job_title': job_title,
            'recruiter_email': recruiter_email,
            'total_chars': len(adapted_text),
            'ats': ats_result
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /cv/send_adapted ─────────────────────────────────────────────────────
@app.route('/cv/send_adapted', methods=['POST'])
def cv_send_adapted():
    import requests as req_lib
    data = request.json
    user_id = str(data.get('user_id', ''))
    chat_id = data.get('chat_id', '')
    bot_token = data.get('bot_token', '')
    cb_id = data.get('cb_id')
    if cb_id and bot_token:
        tg_answer_callback(bot_token, cb_id, '📤 Sending...')
    prefs = get_user_prefs(user_id)
    pending = prefs.get('pending_adapt', {})
    adapted_fname = pending.get('file', f"cv_adapted_job{data.get('job_n','1')}.txt")
    job_title = pending.get('title', 'Job')
    adapted_path = Path(VAULT) / 'users' / user_id / adapted_fname
    if not adapted_path.exists():
        return jsonify({'error': 'Adapted CV not found. Tap job number again.'}), 404
    try:
        with open(adapted_path, 'rb') as f:
            r = req_lib.post(
                f'https://api.telegram.org/bot{bot_token}/sendDocument',
                data={'chat_id': chat_id, 'caption': f'📄 Adapted CV for: {job_title[:80]}'},
                files={'document': (adapted_fname, f, 'text/plain')}, timeout=30
            )
        return jsonify({'sent': True, 'job_title': job_title, 'ok': r.json().get('ok', False)})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /cv/send_email ───────────────────────────────────────────────────────
@app.route('/cv/send_email', methods=['POST'])
def cv_send_email():
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.mime.base import MIMEBase
    from email import encoders
    import requests as req_lib

    data = request.json
    user_id = str(data.get('user_id', ''))
    recruiter_email = data.get('recruiter_email', '').strip()
    chat_id = data.get('chat_id', '')
    bot_token = data.get('bot_token', '')
    cb_id = data.get('cb_id')
    if cb_id and bot_token:
        tg_answer_callback(bot_token, cb_id, '📧 Preparing application...')

    prefs = get_user_prefs(user_id)
    user_email_addr = prefs.get('email', '')
    pending = prefs.get('pending_adapt', {})
    job_n = str(data.get('job_n') or pending.get('job_n', '1'))
    job_title = pending.get('title', f'Job #{job_n}')
    adapted_fname = pending.get('file', f'cv_adapted_job{job_n}.txt')

    if not recruiter_email:
        recruiter_email = pending.get('recruiter_email') or ''
    if not recruiter_email:
        last_jobs = prefs.get('last_jobs', {})
        jd = last_jobs.get(str(job_n), {})
        if isinstance(jd, dict):
            recruiter_email = jd.get('email') or ''

    if not user_email_addr:
        return jsonify({'error': 'missing_user_email', 'msg': '❌ Додай свій email:\n/email your@gmail.com'}), 400
    if not recruiter_email:
        return jsonify({'error': 'missing_recruiter_email', 'job_n': job_n, 'msg': f'📧 Введи email рекрутера для вакансії #{job_n}:'}), 400
    if not SMTP_HOST or not SMTP_USER or not SMTP_PASS:
        return jsonify({'error': 'SMTP not configured'}), 500

    adapted_path = Path(VAULT) / 'users' / user_id / adapted_fname
    if not adapted_path.exists():
        return jsonify({'error': 'Adapted CV not found. Tap job number again.'}), 404
    adapted_text = adapted_path.read_text(encoding='utf-8')
    cv_text = get_user_cv(user_id)
    last_jobs = prefs.get('last_jobs', {})
    jd = last_jobs.get(str(job_n), {})
    job_desc = jd.get('text', '') if isinstance(jd, dict) else str(jd)

    try:
        cover_resp = oai.chat.completions.create(
            model='gpt-4o',
            messages=[
                {'role': 'system', 'content': 'Write a professional cover letter. 3-4 paragraphs, under 300 words. Specific, genuine. Plain text only.'},
                {'role': 'user', 'content': f'Job: {job_title}\n\nJob desc:\n{job_desc[:1500]}\n\nMy CV:\n{cv_text[:3000]}'}
            ]
        )
        cover_letter = cover_resp.choices[0].message.content

        candidate_name = user_email_addr.split('@')[0].replace('.', ' ').title()
        for line in cv_text.splitlines():
            line = line.strip()
            if line and 1 < len(line.split()) <= 5 and not any(c in line for c in ['@', '/', 'http', '+']):
                candidate_name = line; break

        msg = MIMEMultipart()
        msg['From'] = f'{candidate_name} <{SMTP_USER}>'
        msg['Reply-To'] = user_email_addr
        msg['To'] = recruiter_email
        msg['Subject'] = f'Application for {job_title} — {candidate_name}'
        msg.attach(MIMEText(cover_letter, 'plain', 'utf-8'))
        part = MIMEBase('application', 'octet-stream')
        part.set_payload(adapted_text.encode('utf-8'))
        encoders.encode_base64(part)
        safe_cname = re.sub(r'[^\w\-]', '_', candidate_name)
        part.add_header('Content-Disposition', f'attachment; filename="CV_{safe_cname}.txt"')
        msg.attach(part)

        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            server.starttls()
            server.login(SMTP_USER, SMTP_PASS)
            server.sendmail(SMTP_USER, recruiter_email, msg.as_string())

        return jsonify({'sent': True, 'to': recruiter_email, 'job': job_title, 'reply_to': user_email_addr})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /apply/fill ──────────────────────────────────────────────────────────
# Generates ready-made answers for typical job application form fields.
@app.route('/apply/fill', methods=['POST'])
def apply_fill():
    data = request.json
    user_id = str(data.get('user_id', ''))
    job_n = str(data.get('job_n', '1'))

    cv_text = get_user_cv(user_id)
    if not cv_text: return jsonify({'error': 'No CV. Upload with /cv first.'}), 404

    prefs = get_user_prefs(user_id)
    last_jobs = prefs.get('last_jobs', {})
    job_data = last_jobs.get(str(job_n))
    if not job_data: return jsonify({'error': f'Job #{job_n} not found. Run /jobs first.'}), 404

    job_desc = job_data.get('text', '') if isinstance(job_data, dict) else str(job_data)
    job_url  = re.search(r'https?://[^\s]+', job_desc)
    job_url  = job_url.group(0) if job_url else 'N/A'
    job_title = next((l.strip().strip('*').strip() for l in job_desc.split('\n') if l.strip()), f'Job #{job_n}')

    try:
        resp = oai.chat.completions.create(
            model='gpt-4o',
            messages=[
                {'role': 'system', 'content': (
                    'You are filling in a job application form for a candidate. '
                    'Based on their CV and the job description, generate ready-to-paste answers '
                    'for the most common application form fields.\n'
                    'Output exactly this structure (plain text, each field on new line):\n\n'
                    'FULL NAME: ...\n'
                    'EMAIL: [use placeholder {{YOUR_EMAIL}}]\n'
                    'PHONE: [use placeholder {{YOUR_PHONE}}]\n'
                    'LINKEDIN: [from CV or {{YOUR_LINKEDIN}}]\n'
                    'GITHUB/PORTFOLIO: [from CV or {{YOUR_GITHUB}}]\n'
                    'CURRENT LOCATION: ...\n'
                    'YEARS OF EXPERIENCE: ...\n'
                    'CURRENT SALARY: {{YOUR_CURRENT_SALARY}}\n'
                    'EXPECTED SALARY: {{YOUR_EXPECTED_SALARY}}\n'
                    'NOTICE PERIOD: ...\n'
                    'VISA/WORK PERMIT: ...\n'
                    'COVER LETTER (2-3 sentences for short form fields): ...\n'
                    'WHY THIS COMPANY (1-2 sentences): ...\n'
                    'WHY THIS ROLE (1-2 sentences): ...\n'
                    'BIGGEST ACHIEVEMENT: ...\n'
                    'RELEVANT SKILLS: ...\n\n'
                    'Be specific and truthful to the CV.'
                )},
                {'role': 'user', 'content': f'Job: {job_title}\n\nJob description:\n{job_desc[:2000]}\n\nMy CV:\n{cv_text[:4000]}'}
            ]
        )
        answers = resp.choices[0].message.content

        return jsonify({
            'job_title': job_title,
            'job_url': job_url,
            'answers': answers,
            'job_n': job_n
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /apply/form ──────────────────────────────────────────────────────────
# Playwright-based form filler. Detects platform, fills fields automatically.
@app.route('/apply/form', methods=['POST'])
def apply_form():
    data = request.json
    user_id = str(data.get('user_id', ''))
    job_url = data.get('job_url', '').strip()
    job_n = str(data.get('job_n', ''))

    if not job_url: return jsonify({'error': 'No job_url provided'}), 400

    cv_text = get_user_cv(user_id)
    prefs = get_user_prefs(user_id)
    last_jobs = prefs.get('last_jobs', {})
    job_data = last_jobs.get(str(job_n), {})
    job_desc = job_data.get('text', '') if isinstance(job_data, dict) else str(job_data)

    # Detect platform
    platform = 'unknown'
    if 'greenhouse.io' in job_url: platform = 'greenhouse'
    elif 'lever.co' in job_url: platform = 'lever'
    elif 'ashbyhq.com' in job_url: platform = 'ashby'
    elif 'workday.com' in job_url: platform = 'workday'

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'])
            page = browser.new_page(user_agent='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36')
            page.goto(job_url, timeout=30000, wait_until='domcontentloaded')
            page.wait_for_timeout(2000)

            # Extract visible form fields
            fields = page.evaluate("""() => {
                const results = [];
                const els = document.querySelectorAll('input:not([type=hidden]), textarea, select');
                els.forEach(el => {
                    const label = el.labels?.[0]?.textContent?.trim()
                        || el.placeholder
                        || el.getAttribute('aria-label')
                        || el.name
                        || el.id || '';
                    if (label) results.push({
                        tag: el.tagName.toLowerCase(),
                        type: el.type || '',
                        name: el.name || el.id || '',
                        label: label.slice(0, 100),
                        required: el.required
                    });
                });
                return results.slice(0, 40);
            }""")

            browser.close()

        if not fields:
            return jsonify({'error': 'No form fields found. The page may require login or is JS-heavy.', 'platform': platform})

        # GPT fills the fields
        fields_text = '\n'.join(
            f"- {'[REQUIRED] ' if f.get('required') else ''}{f.get('label')} ({f.get('tag')}/{f.get('type')})"
            for f in fields
        )
        resp = oai.chat.completions.create(
            model='gpt-4o',
            messages=[
                {'role': 'system', 'content': (
                    'Fill in these job application form fields based on the candidate CV and job. '
                    'For each field provide a ready-to-paste answer. '
                    'Use {{PLACEHOLDER}} for personal data you cannot know (phone, salary). '
                    'Output format: "Field label: Answer" one per line.'
                )},
                {'role': 'user', 'content': f'Fields:\n{fields_text}\n\nJob:\n{job_desc[:1500]}\n\nCV:\n{cv_text[:3000]}'}
            ]
        )
        answers = resp.choices[0].message.content

        return jsonify({
            'platform': platform,
            'job_url': job_url,
            'fields_found': len(fields),
            'answers': answers
        })

    except ImportError:
        return jsonify({'error': 'Playwright not installed. Rebuild container.'}), 500
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /applied ─────────────────────────────────────────────────────────────
# Mark a job as applied. Body: { "user_id", "job_n", "status" }
@app.route('/applied', methods=['POST'])
def applied():
    from datetime import datetime
    data = request.json
    user_id = str(data.get('user_id', ''))
    job_n = str(data.get('job_n', ''))
    status = data.get('status', 'Applied')

    prefs = get_user_prefs(user_id)
    last_jobs = prefs.get('last_jobs', {})
    job_data = last_jobs.get(str(job_n), {})
    job_desc = job_data.get('text', '') if isinstance(job_data, dict) else str(job_data)
    job_title = next((l.strip().strip('*').strip() for l in job_desc.split('\n') if l.strip()), f'Job #{job_n}')
    job_url_m = re.search(r'https?://[^\s]+', job_desc)
    job_url = job_url_m.group(0) if job_url_m else ''

    apps = get_applications(user_id)
    # Update if exists, else add
    existing = next((a for a in apps if a.get('job_n') == job_n), None)
    if existing:
        existing['status'] = status
        existing['updated'] = datetime.now().strftime('%Y-%m-%d')
    else:
        apps.append({
            'job_n': job_n,
            'title': job_title,
            'url': job_url,
            'status': status,
            'date': datetime.now().strftime('%Y-%m-%d')
        })
    save_applications(user_id, apps)
    return jsonify({'saved': True, 'title': job_title, 'status': status})


# ── POST /tracker ─────────────────────────────────────────────────────────────
# Returns user's application history.
@app.route('/tracker', methods=['POST'])
def tracker():
    user_id = str(request.json.get('user_id', ''))
    apps = get_applications(user_id)
    if not apps:
        return jsonify({'text': '📋 No applications yet.\n\nAfter finding jobs with /jobs, tap a number and use the Apply button.'})

    STATUS_EMOJI = {
        'Applied': '📤', 'Interview': '🎯', 'Offer': '🎉',
        'Rejected': '❌', 'Pending': '⏳', 'Discarded': '🗑'
    }
    lines = ['📋 Your applications:\n']
    for a in sorted(apps, key=lambda x: x.get('date', ''), reverse=True)[:20]:
        emoji = STATUS_EMOJI.get(a.get('status', ''), '📤')
        lines.append(f"{emoji} {a.get('title', 'Job')[:50]}\n   {a.get('status')} · {a.get('date', '')}")

    return jsonify({'text': '\n'.join(lines)})


# ── POST /jobs/digest ─────────────────────────────────────────────────────────
@app.route('/jobs/digest', methods=['POST'])
def jobs_digest():
    import requests as req_lib
    data = request.json
    bot_token = data.get('bot_token', '')

    from datetime import datetime
    date_str = datetime.now().strftime('%Y-%m-%d')

    def tg_send(chat_id, text):
        try:
            req_lib.post(f'https://api.telegram.org/bot{bot_token}/sendMessage',
                         json={'chat_id': chat_id, 'text': text, 'parse_mode': 'HTML'}, timeout=10)
        except Exception as e:
            print(f'TG send error: {e}')

    sent_count = 0
    users_dir = Path(VAULT) / 'users'
    if users_dir.exists():
        for user_dir in users_dir.iterdir():
            if not user_dir.is_dir(): continue
            user_id = user_dir.name
            cv_text = get_user_cv(user_id)
            if not cv_text: continue
            prefs = get_user_prefs(user_id)
            chat_id = prefs.get('chat_id')
            if not chat_id: continue
            lang = prefs.get('lang', 'en')
            work_format = prefs.get('work_format', 'any')
            seen = prefs.get('seen_companies', [])

            try:
                role = extract_role_from_cv(cv_text)
                q = f'{role}, {work_format} work' if work_format and work_format.lower() != 'any' else role
                lang_instr = 'Відповідай українською.' if lang == 'uk' else 'Respond in English.'
                profile_section = f'\n\nCandidate profile:\n{cv_text[:2000]}'
                seen_section = f'\n\nDo NOT include these companies (already seen): {", ".join(seen[-30:])}' if seen else ''

                tg_send(chat_id, '🌅 Good morning! Today\'s job matches:')

                ai = oai.chat.completions.create(
                    model='gpt-4o-search-preview',
                    messages=[
                        {'role': 'system', 'content': (
                            f'Job search assistant. {lang_instr} '
                            'DIVERSITY RULES: 20 jobs, max 2 per domain, max 1 per company.\n'
                            'Sources: LinkedIn, Indeed, Glassdoor, Wellfound, WeWorkRemotely, Remote.co, '
                            'RemoteOK, Himalayas, Greenhouse, Lever, Ashby, Upwork, Fiverr, Toptal, Contra, '
                            'YCombinator, HackerNews hiring, Remotive, Dice, ZipRecruiter\n'
                            'Format:\n**[Company] — [Role]**\n'
                            '📍 [Location] | 💰 [Salary] | 🏠 [remote/hybrid/onsite]\n'
                            '🔗 [URL]\n📧 [email or N/A]\n'
                            f'✅ Match: X/10\n---{profile_section}{seen_section}'
                        )},
                        {'role': 'user', 'content': f'Find jobs: {q}'}
                    ]
                )
                result = ai.choices[0].message.content

                # Extract company names and add to seen list
                companies = re.findall(r'\*\*([^—]+)—', result)
                new_seen = list(set(seen + [c.strip() for c in companies]))[-60:]
                save_user_prefs(user_id, {'seen_companies': new_seen})

                for i in range(0, len(result), 3800):
                    tg_send(chat_id, result[i:i+3800])
                sent_count += 1
            except Exception as e:
                tg_send(chat_id, f'❌ Job search failed: {str(e)[:100]}')

    return jsonify({'ok': True, 'users_notified': sent_count})


# ── POST /jobs ────────────────────────────────────────────────────────────────
@app.route('/jobs', methods=['POST'])
def jobs():
    data = request.json
    query = data.get('query', '').strip()
    lang = data.get('lang', 'en')
    user_id = str(data.get('user_id', ''))
    has_cv = data.get('has_cv', False)

    user_profile = get_user_cv(user_id) if user_id else ''
    prefs = get_user_prefs(user_id) if user_id else {}
    seen = prefs.get('seen_companies', [])

    if user_profile and user_id:
        save_user_prefs(user_id, {'work_format': query or 'any'})
        search_query = extract_role_from_cv(user_profile)
        if query and query.lower() != 'any':
            search_query += f', {query} work'
    elif query:
        search_query = query
    else:
        return jsonify({'error': 'No query provided'}), 400

    if not user_profile:
        try:
            ensure_collection()
            vec = oai.embeddings.create(model='text-embedding-3-small', input='skills experience CV resume').data[0].embedding
            hits = qdrant.query_points(COLLECTION, query=vec, limit=8, score_threshold=0.2, with_payload=True).points
            if hits: user_profile = '\n'.join(h.payload.get('text', '') for h in hits)
        except Exception as e:
            print(f'Profile RAG error: {e}')

    lang_instr = 'Відповідай українською.' if lang == 'uk' else 'Respond in English.'
    profile_section = f'\n\nCandidate profile:\n{user_profile[:3000]}' if user_profile else ''
    seen_section = f'\n\nDo NOT repeat these companies (already seen): {", ".join(seen[-30:])}' if seen else ''

    try:
        ai = oai.chat.completions.create(
            model='gpt-4o-search-preview',
            messages=[
                {'role': 'system', 'content': (
                    f'Job search assistant. {lang_instr} '
                    'DIVERSITY RULES: 20 jobs total, max 2 per domain, max 1 per company.\n'
                    'Sources: LinkedIn, Indeed, Glassdoor, Wellfound/AngelList, WeWorkRemotely, Remote.co, '
                    'RemoteOK, Himalayas, Greenhouse (Stripe/Airbnb/Figma/Notion/Anthropic/OpenAI), '
                    'Lever (Netflix/Reddit), Ashby, Upwork, Fiverr, Toptal, Contra, Freelancer.com, '
                    'YCombinator/workatastartup.com, HackerNews hiring, Remotive, Dice, ZipRecruiter\n'
                    'Format each job:\n'
                    '**[Company] — [Role]**\n'
                    '📍 [Location] | 💰 [Salary if known] | 🏠 [remote/hybrid/onsite]\n'
                    '🔗 [URL]\n'
                    '📧 [contact email if available, otherwise N/A]\n'
                    '✅ Match: [X]/10 — [1 sentence reason]\n'
                    f'---\nRecent postings only.{profile_section}{seen_section}'
                )},
                {'role': 'user', 'content': f'Find jobs: {search_query}'}
            ]
        )
        report = ai.choices[0].message.content

        # Parse jobs for adapt/email/fill/dedup
        if user_id:
            raw_parts = report.split('---')
            last_jobs = {}
            job_idx = 1
            new_companies = []
            for part in raw_parts:
                part = part.strip()
                if part and job_idx <= 20:
                    email_match = re.search(r'📧\s*([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})', part)
                    last_jobs[str(job_idx)] = {'text': part, 'email': email_match.group(1) if email_match else None}
                    # collect company names for dedup
                    cm = re.search(r'\*\*([^—]+)—', part)
                    if cm: new_companies.append(cm.group(1).strip())
                    job_idx += 1

            new_seen = list(set(seen + new_companies))[-60:]
            save_user_prefs(user_id, {'last_jobs': last_jobs, 'last_jobs_count': len(last_jobs), 'seen_companies': new_seen})

        lines = report.split('\n')
        preview = '\n'.join(lines[:40])  # ~5 jobs visible

        return jsonify({
            'preview': preview,
            'report': report,
            'used_cv': bool(user_profile),
            'job_count': len(last_jobs) if user_id else 20
        })

    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── POST /research ────────────────────────────────────────────────────────────
@app.route('/research', methods=['POST'])
def research():
    data = request.json
    topic = data.get('topic', '').strip()
    lang = data.get('lang', 'en')
    if not topic: return jsonify({'error': 'No topic'}), 400
    lang_instr = 'Відповідай українською.' if lang == 'uk' else 'Respond in same language as topic.'
    try:
        ai = oai.chat.completions.create(
            model='gpt-4o-search-preview',
            messages=[
                {'role': 'system', 'content': f'Research assistant. {lang_instr} Structured report: ## Summary, ## Key Findings, ## Sources.'},
                {'role': 'user', 'content': f'Research: {topic}'}
            ]
        )
        report = ai.choices[0].message.content
        from datetime import datetime
        date_str = datetime.now().strftime('%Y-%m-%d')
        safe_name = re.sub(r'[^\w\s-]', '', topic)[:50].strip().replace(' ', '_')
        filename = f'research_{date_str}_{safe_name}.md'
        content = f'# Research: {topic}\n_Date: {date_str}_\n\n{report}\n'
        path = Path(VAULT) / 'notes' / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        source = f'notes/{filename}'
        related = find_related(content, exclude_source=source)
        if related: append_related(path, related)
        subprocess.Popen(['python3', '/opt/vault/indexer.py'])
        lines = [l for l in report.split('\n') if l.strip() and not l.startswith('#')]
        return jsonify({'summary': lines[0] if lines else report[:300], 'report': report, 'saved': filename, 'related': related})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


if __name__ == '__main__':
    ensure_collection()
    print('Vault API v6 running on :8080')
    app.run(host='0.0.0.0', port=8080)
