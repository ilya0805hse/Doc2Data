"""SQLite storage and validation for Text Extraction workflows and exports."""
from pathlib import Path
import re
import time
import uuid

import extraction_models
import providers
import text_conversion
import workspace_store as ws

ACTIVE_STATUSES = ('running', 'stopping')


class WorkflowStopped(Exception):
    pass


WORKFLOW_FIELDS = '''id, title, status, format, method, provider, model, languages,
                     pages_done, page_count, files_done, file_count, error'''


def migrate(connection):
    with connection() as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS text_sources (
            id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
            name TEXT NOT NULL, size INTEGER NOT NULL, data BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS text_workflows (
            id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, source_id TEXT NOT NULL,
            source_name TEXT NOT NULL, title TEXT NOT NULL DEFAULT 'New workflow',
            status TEXT NOT NULL DEFAULT 'draft', format TEXT, method TEXT,
            provider TEXT, model TEXT, languages TEXT,
            pages_done INTEGER NOT NULL DEFAULT 0, page_count INTEGER NOT NULL DEFAULT 0,
            error TEXT, output_name TEXT, output BLOB, created REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS text_workflows_workspace ON text_workflows(workspace_id, created);
        CREATE TABLE IF NOT EXISTS text_exports (
            id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, workflow_id TEXT NOT NULL,
            name TEXT NOT NULL, data BLOB NOT NULL, created REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS text_exports_workspace ON text_exports(workspace_id, created);
        CREATE TABLE IF NOT EXISTS text_workflow_sources (
            workflow_id TEXT NOT NULL, source_id TEXT NOT NULL, position INTEGER NOT NULL,
            PRIMARY KEY (workflow_id, source_id)
        );
        ''')
        db.execute('BEGIN IMMEDIATE')
        if any(index['origin'] == 'u' for index in db.execute('PRAGMA index_list(text_sources)')):
            db.execute('ALTER TABLE text_sources RENAME TO text_sources_single')
            db.execute('''CREATE TABLE text_sources (id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                          name TEXT NOT NULL, size INTEGER NOT NULL, data BLOB NOT NULL)''')
            db.execute('INSERT INTO text_sources SELECT * FROM text_sources_single')
            db.execute('DROP TABLE text_sources_single')
        db.execute('CREATE INDEX IF NOT EXISTS text_sources_workspace ON text_sources(workspace_id)')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(text_workflows)')}
        for field in ('files_done', 'file_count'):
            if field not in columns:
                db.execute(f'ALTER TABLE text_workflows ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0')
        db.execute('''INSERT OR IGNORE INTO text_workflow_sources
                      SELECT id, source_id, 0 FROM text_workflows
                      WHERE NOT EXISTS (SELECT 1 FROM text_workflow_sources WHERE workflow_id=text_workflows.id)''')
        db.execute('''INSERT OR IGNORE INTO text_exports (id, workspace_id, workflow_id, name, data, created)
                      SELECT id, workspace_id, id, output_name, output, created
                      FROM text_workflows WHERE output IS NOT NULL AND output_name IS NOT NULL''')
        db.execute('UPDATE text_workflows SET output=NULL, output_name=NULL WHERE output IS NOT NULL')


def workspace_info(db, wid):
    ws.workspace(db, wid)
    sources = db.execute('SELECT id,name,size FROM text_sources WHERE workspace_id=? ORDER BY rowid DESC', (wid,)).fetchall()
    workflows = [dict(row) for row in db.execute(f'SELECT {WORKFLOW_FIELDS} FROM text_workflows WHERE workspace_id=? ORDER BY created DESC',
                                                (wid,))]
    links = db.execute('''SELECT link.workflow_id, link.source_id FROM text_workflow_sources link
                          JOIN text_workflows w ON w.id=link.workflow_id
                          WHERE w.workspace_id=? ORDER BY link.position''', (wid,))
    by_workflow = {workflow['id']: [] for workflow in workflows}
    for row in links:
        by_workflow[row['workflow_id']].append(row['source_id'])
    for workflow in workflows:
        workflow['source_ids'] = by_workflow[workflow['id']]
    exports = db.execute('SELECT id,workflow_id,name,created FROM text_exports WHERE workspace_id=? ORDER BY created DESC, rowid DESC',
                         (wid,)).fetchall()
    return dict(sources=[dict(row) for row in sources], workflows=workflows, exports=[dict(row) for row in exports])


def selection(ids, message):
    if not isinstance(ids, list) or not ids or not all(isinstance(item, str) and item for item in ids):
        raise ValueError(message)
    return list(dict.fromkeys(ids))


def get_export(db, wid, export_id):
    ws.workspace(db, wid)
    row = db.execute('SELECT name,data FROM text_exports WHERE workspace_id=? AND id=?', (wid, export_id)).fetchone()
    if not row:
        raise ValueError('Export not found in this workspace.')
    return row


def selected_exports(db, wid, export_ids):
    ws.workspace(db, wid)
    ids = selection(export_ids, 'Select at least one export.')
    for export_id in ids:
        if not db.execute('SELECT 1 FROM text_exports WHERE workspace_id=? AND id=?', (wid, export_id)).fetchone():
            raise ValueError('Export not found in this workspace.')
    return ids


def delete_exports(db, wid, export_ids):
    db.execute('BEGIN IMMEDIATE')
    ids = selected_exports(db, wid, export_ids)
    db.executemany('DELETE FROM text_exports WHERE workspace_id=? AND id=?',
                   ((wid, export_id) for export_id in ids))


def export_name(source_name, options):
    label = 'OCR'
    if options['method'] == 'llm' and options['format'] != 'pdf':
        model = options['model']
        family = extraction_models.family(model)
        short_names = {'lightonocr': 'LightOCR', 'glm-ocr': 'GLM-OCR', 'paddleocr': 'PaddleOCR'}
        short = short_names.get(family) or re.sub(r'[^\w.-]+', '-', model.rsplit('/', 1)[-1]).strip('.-')[:48]
        label = 'LLM_' + short if short else 'LLM'
    suffix = f"_{label}.{options['format']}"
    stem = Path(source_name).stem.encode('utf-8')[:255 - len(suffix.encode('utf-8'))].decode('utf-8', errors='ignore')
    return stem + suffix


def add_source(db, wid, name, raw):
    text_conversion.validate_source(name, raw)
    db.execute('BEGIN IMMEDIATE')
    ws.workspace(db, wid)
    source_id = uuid.uuid4().hex
    db.execute('INSERT INTO text_sources VALUES (?,?,?,?,?)', (source_id, wid, name, len(raw), raw))
    return source_id


def remove_source(db, wid, source_id):
    db.execute('BEGIN IMMEDIATE')
    ws.workspace(db, wid)
    running = db.execute('''SELECT 1 FROM text_workflows w JOIN text_workflow_sources link ON link.workflow_id=w.id
                            WHERE w.workspace_id=? AND link.source_id=? AND w.status IN ('running','stopping')''',
                         (wid, source_id)).fetchone()
    if running:
        raise ValueError('Wait for the current workflow to finish before removing the source.')
    db.execute('DELETE FROM text_sources WHERE workspace_id=? AND id=?', (wid, source_id))


def selected_sources(db, wid, source_ids):
    ids = selection(source_ids, 'Select at least one source document.')
    sources = {row['id']: row for row in db.execute('SELECT id,name FROM text_sources WHERE workspace_id=?', (wid,))}
    if any(source_id not in sources for source_id in ids):
        raise ValueError('A selected source document is unavailable in this workspace.')
    return [sources[source_id] for source_id in ids]


def save_workflow_sources(db, workflow_id, sources):
    db.execute('DELETE FROM text_workflow_sources WHERE workflow_id=?', (workflow_id,))
    db.executemany('INSERT INTO text_workflow_sources VALUES (?,?,?)',
                   ((workflow_id, source['id'], position) for position, source in enumerate(sources)))


def create(db, wid, source_ids):
    db.execute('BEGIN IMMEDIATE')
    ws.workspace(db, wid)
    sources = selected_sources(db, wid, source_ids)
    workflow_id = uuid.uuid4().hex
    first = sources[0]
    db.execute('INSERT INTO text_workflows (id,workspace_id,source_id,source_name,created) VALUES (?,?,?,?,?)',
               (workflow_id, wid, first['id'], first['name'], time.time()))
    save_workflow_sources(db, workflow_id, sources)
    return workflow_id


def get(db, wid, workflow_id, fields=WORKFLOW_FIELDS):
    ws.workspace(db, wid)
    row = db.execute(f'SELECT {fields} FROM text_workflows WHERE workspace_id=? AND id=?', (wid, workflow_id)).fetchone()
    if not row:
        raise ValueError('Workflow not found in this workspace.')
    return row


def update(db, wid, workflow_id, action, title=None):
    db.execute('BEGIN IMMEDIATE')
    row = get(db, wid, workflow_id, 'status')
    if action == 'rename':
        if not isinstance(title, str) or not title.strip():
            raise ValueError('Enter a workflow name.')
        db.execute('UPDATE text_workflows SET title=? WHERE id=?', (title.strip()[:120], workflow_id))
    elif action == 'delete':
        if row['status'] in ACTIVE_STATUSES:
            raise ValueError('Wait for the current workflow to finish before deleting it.')
        db.execute('DELETE FROM text_exports WHERE workflow_id=?', (workflow_id,))
        db.execute('DELETE FROM text_workflow_sources WHERE workflow_id=?', (workflow_id,))
        db.execute('DELETE FROM text_workflows WHERE id=?', (workflow_id,))


def run_options(config, body):
    output = body.get('format')
    method = body.get('method')
    if output not in tuple(text_conversion.OUTPUT_TYPES) or method not in ('ocr', 'llm'):
        raise ValueError('Choose an output format and processing method.')
    options = dict(format=output, method=method)
    if method == 'ocr' or output == 'pdf':
        languages = body.get('languages') or config['ocr_languages']
        if not isinstance(languages, str) or len(languages) > 160 or not text_conversion.LANGUAGE_PATTERN.fullmatch(languages):
            raise ValueError('OCR languages must be language codes separated by + (for example eng+rus).')
        options['languages'] = languages
        if method == 'ocr':
            return options, []
    provider_id = body.get('provider')
    profile = next((p for p in config['providers'] if p['id'] == provider_id), None)
    model = body.get('model')
    if profile is None or not isinstance(model, str) or not model.strip() or len(model) > 200:
        raise ValueError('Choose a provider and enter an image-capable model.')
    options.update(provider=provider_id, model=model.strip())
    if output == 'pdf':
        return options, []
    if not providers.image_input_supported(profile, model.strip()):
        raise ValueError(f'{model.strip()} does not accept images on DeepSeek. Choose deepseek-flash for image transcription.')
    vision_config = providers.normalize(config)
    vision_config['provider'] = profile['id']
    next(p for p in vision_config['providers'] if p['id'] == provider_id)['model'] = model.strip()
    options['config'] = vision_config
    targets = providers.remote_extraction_targets(vision_config, 'text')
    return options, [{**target, 'kind': 'vision'} for target in targets]


def start(db, wid, workflow_id, options, *, source_ids=None):
    db.execute('BEGIN IMMEDIATE')
    row = get(db, wid, workflow_id, 'status')
    if row['status'] in ACTIVE_STATUSES:
        raise ValueError('This workflow is already running.')
    count = db.execute("SELECT COUNT(*) FROM text_workflows WHERE status IN ('running','stopping')").fetchone()[0]
    if count >= 2:
        raise ValueError('Two text workflows are already running. Wait for one to finish.')
    if source_ids is None:
        # Older callers may still use the workflow's last saved selection.
        sources = db.execute('''SELECT s.id,s.name FROM text_workflow_sources link
                                JOIN text_sources s ON s.id=link.source_id AND s.workspace_id=?
                                WHERE link.workflow_id=? ORDER BY link.position''', (wid, workflow_id)).fetchall()
        if not sources:
            raise ValueError('All workflow source documents were removed. Select files to run the workflow.')
    else:
        sources = selected_sources(db, wid, source_ids)
    save_workflow_sources(db, workflow_id, sources)
    db.execute('''UPDATE text_workflows SET status='running', format=?, method=?, provider=?, model=?,
                  languages=?, pages_done=0, page_count=0, files_done=0, file_count=?, error=NULL WHERE id=?''',
               (*(options.get(field) for field in ('format', 'method', 'provider', 'model', 'languages')),
                len(sources), workflow_id))
    return sources


def stop(db, wid, workflow_id):
    db.execute('BEGIN IMMEDIATE')
    get(db, wid, workflow_id, 'id')
    db.execute("UPDATE text_workflows SET status='stopping' WHERE id=? AND status='running'", (workflow_id,))


def mark_interrupted(connection):
    with connection() as db:
        db.execute("""UPDATE text_workflows SET status='error', error='The server restarted before this workflow finished.'
                      WHERE status='running'""")
        db.execute("UPDATE text_workflows SET status='stopped' WHERE status='stopping'")


def run(connection, workflow_id, sources, options, provider_call):
    def check_cancelled():
        with connection() as db:
            row = db.execute('SELECT status FROM text_workflows WHERE id=?', (workflow_id,)).fetchone()
        if not row or row['status'] != 'running':
            raise WorkflowStopped()

    def progress(done, total):
        check_cancelled()
        with connection() as db:
            db.execute("UPDATE text_workflows SET pages_done=?,page_count=? WHERE id=? AND status='running'",
                       (done, total, workflow_id))

    def call_model(config, messages, **kwargs):
        return provider_call(config, messages, **kwargs, check_cancelled=check_cancelled)

    failures = []
    try:
        for index, source in enumerate(sources):
            progress(0, 0)
            try:
                with connection() as db:
                    raw = db.execute('SELECT data FROM text_sources WHERE id=?', (source['id'],)).fetchone()['data']
                name = export_name(source['name'], options)
                output = text_conversion.convert(source['name'], raw, options, call_model, progress,
                                                 check_cancelled=check_cancelled)
            except WorkflowStopped:
                raise
            except Exception as error:
                failures.append(f"{source['name']}: {error}")
                output = None
            with connection() as db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT status,workspace_id FROM text_workflows WHERE id=?', (workflow_id,)).fetchone()
                if not row or row['status'] != 'running':
                    raise WorkflowStopped()
                if output is not None:
                    db.execute('INSERT INTO text_exports (id,workspace_id,workflow_id,name,data,created) VALUES (?,?,?,?,?,?)',
                               (uuid.uuid4().hex, row['workspace_id'], workflow_id, name, output, time.time()))
                db.execute('UPDATE text_workflows SET files_done=?,error=? WHERE id=?',
                           (index + 1, '\n'.join(failures) or None, workflow_id))
            del output
        with connection() as db:
            changed = db.execute("UPDATE text_workflows SET status=? WHERE id=? AND status='running'",
                                 ('error' if failures else 'complete', workflow_id))
            if not changed.rowcount:
                raise WorkflowStopped()
    except Exception as error:
        with connection() as db:
            db.execute("UPDATE text_workflows SET status='stopped' WHERE id=? AND status='stopping'", (workflow_id,))
            if not isinstance(error, WorkflowStopped):
                db.execute("UPDATE text_workflows SET status='error',error=? WHERE id=? AND status='running'",
                           (str(error), workflow_id))
