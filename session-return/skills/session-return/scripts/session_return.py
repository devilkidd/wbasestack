"""Portable session-return storage. Python 3.9+, standard library."""
import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid

ASSETS = Path(__file__).resolve().parents[1] / 'assets'
SCHEMA, INDEX = [json.loads((ASSETS / f'{name}.schema.json').read_text('utf-8')) for name in ('session', 'index')]
CHANNELS = SCHEMA['properties']['processing']['required']
SECRET = re.compile(r'(?i)(?:\b(?:password|passwd|api[_-]?key|token|secret|cookie|密码|密钥)\s*["\']?\s*[:=：]\s*["\']?[^\s"\',}{]{4,}|\bBearer\s+[\w.-]{6,}|\b(?:sk-|ghp_|github_pat_|xox[baprs]-)[\w-]{10,}|-----BEGIN [\w ]*PRIVATE KEY-----|://[^/\s]+:[^/\s]+@)')


def check(ok, problem):
    if not ok:
        raise ValueError(problem)


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def validate(x, rule, where='record'):
    # These are exactly the keywords used by the two packaged schemas.
    names = {str:'string', int:'integer', bool:'boolean', dict:'object', list:'array', type(None):'null'}
    if 'enum' in rule:
        check(x in rule['enum'], 'invalid enum at '+where)
    types = rule.get('type')
    if types:
        check(names.get(type(x)) in (types if isinstance(types, list) else [types]), 'invalid type at '+where)
    for key, op in [('minimum', int.__ge__), ('maximum', int.__le__)]:
        if key in rule:
            check(op(x, rule[key]), 'outside range at '+where)
    if 'properties' in rule:
        check(set(rule['required']) <= x.keys() <= rule['properties'].keys(), 'missing or unknown fields at '+where)
        for k, v in x.items():
            validate(v, rule['properties'][k], where+'.'+k)
    if 'items' in rule:
        for item in x:
            validate(item, rule['items'], where+'[]')
        if rule.get('uniqueItems'):
            check(len(x) == len(set(x)), 'duplicates at '+where)


def atomic(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(not path.is_symlink(), 'refuse symlink target')
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


@contextlib.contextmanager
def lock(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / '.lock').open('a+b') as f:
        if os.name == 'nt':
            import msvcrt
            if not f.tell():
                f.write(b'0')
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        yield


def report(meta, body):
    # JSON flow values are valid YAML 1.2. No YAML dependency needed.
    return '---\n'+''.join(f'{k}: {dumps(v)}\n' for k,v in meta.items())+'---\n'+body


def read_report(path):
    check(not path.is_symlink(), 'report is a link')
    text = path.read_text('utf-8')
    check(text.startswith('---\n'), 'missing frontmatter')
    head, body = text[4:].split('\n---\n', 1)
    meta = {}
    for line in head.split('\n'):
        k, raw = line.split(': ',1)
        check(k not in meta, 'duplicate metadata key')
        meta[k] = json.loads(raw)
    validate(meta, SCHEMA)
    check(str(uuid.UUID(meta['id'])) == meta['id'], 'invalid UUID')
    check(digest(body) == meta['body_hash'], 'manual edit detected, keep original and reconcile')
    check(not SECRET.search(text), 'sensitive content detected')
    return meta, body, digest(text)


def entry(meta, loc, checksum):
    row = {k:meta[k] for k in INDEX['properties'] if k in meta}
    row.update(location=loc, report_hash=checksum)
    if meta['privacy'] == 'restricted':
        row.update(title='Restricted', summary='', category=None, tags=[])
    row['source'] = dict(row['source'], url=None)
    validate(row, INDEX)
    return row


def identity(src):
    if src.get('agent') and src.get('session_id'):
        return (src['agent'], src.get('instance'), src['session_id'])


class Catalog:
    def __init__(self, folder, rebuild=False):
        self.root = folder
        self.index = folder/'index/sessions.jsonl'
        self.registry = folder/'index/projects.json'
        self.projects, self.rows = {}, {}
        if self.registry.exists():
            for p in json.loads(self.registry.read_text('utf-8'))['projects']:
                check(p['id'] not in self.projects and p['session_dir']=='.sessions', 'invalid registry')
                self.projects[p['id']] = p
        self.corrupt = False
        if self.index.exists():
            if not rebuild:
                check(self.index.stat().st_size or not (self.registry.exists() or any((self.root/'inbox').rglob('*.md'))), 'empty index, rebuild first')
            try:
                for line in self.index.read_text('utf-8').splitlines():
                    row = json.loads(line)
                    validate(row, INDEX)
                    check(row['id'] not in self.rows, 'duplicate ID in index')
                    self.rows[row['id']] = row
            except (ValueError, TypeError):
                if not rebuild:
                    raise ValueError('index damaged, run rebuild')
                self.corrupt = True

    def base(self, pid):
        return Path(self.projects[pid]['root']) if pid else self.root

    def locate(self, loc):
        pid = loc['project_id']
        base = self.base(pid)
        expected = base / ('.sessions' if pid else 'inbox')
        path = base / loc['path']
        check(path.suffix=='.md' and not path.is_symlink() and not expected.is_symlink() and
              path.resolve().is_relative_to(expected.resolve()), 'unsafe report path')
        return path

    def commit(self):
        data = ''.join(dumps(self.rows[k])+'\n' for k in sorted(self.rows))
        atomic(self.index, data)
        check(self.index.read_text('utf-8') == data, 'index verification failed')

    def rebuild(self):
        found, offline, seen = {}, [], set()
        check(all(not r['project_id'] or r['project_id'] in self.projects for r in self.rows.values()), 'missing project registration, restore projects.json first')
        for pid in [None, *self.projects]:
            base = self.base(pid)
            folder = base / ('.sessions' if pid else 'inbox')
            if pid and not folder.is_dir():
                offline.append(pid)
                continue
            check(not folder.is_symlink(), 'unexpected link in report directory')
            for path in folder.rglob('*.md'):
                loc = dict(scope='project' if pid else 'global', project_id=pid, path=path.relative_to(base).as_posix())
                m, _, h = read_report(self.locate(loc))
                key = identity(m['source'])
                check(m['project_id']==pid and m['id'] not in found and (not key or key not in seen), 'duplicate or misplaced report')
                seen.add(key)
                found[m['id']] = entry(m,loc,h)
        if self.corrupt:
            check(not offline, 'damaged index and offline projects, reconnect before rebuilding')
            atomic(self.index.with_name('sessions.'+uuid.uuid4().hex+'.bak'), self.index.read_text('utf-8'))
        for id_, row in self.rows.items():
            if row['location']['project_id'] in offline:
                check(id_ not in found, 'offline record conflicts with existing report')
                found[id_] = row
        self.rows = found
        self.commit()
        return dict(return_status='partial' if offline else 'success', records=len(found), offline=offline)

    def prepare(self, data, project):
        check(isinstance(data,dict), 'expected JSON object')
        data = data.copy()
        check(not SECRET.search(dumps(data)), 'sensitive content detected, remove it first')
        src = dict.fromkeys(['agent','instance','session_id','model','url'])
        src['completeness']='unknown'
        src.update(data.pop('source',{}))
        key = identity(src)
        rid = data.pop('id',None)
        matches = [r for r in self.rows.values() if (key and identity(r['source'])==key) or (rid and r['id']==rid)]
        check(len(matches)<=1,'ambiguous source or report ID')
        old = None
        if matches:
            row=matches[0]
            loc=row['location']
            path=self.locate(loc)
            old, _, h=read_report(path)
            check(h==row['report_hash'] and old['id']==row['id'], 'report changed outside index, reconcile first')
            check(not rid or rid==old['id'], 'conflicting ID')
            check(not key or not identity(old['source']) or key==identity(old['source']), 'conflicting source')
            if not key:
                src=old['source']
            check(not project or self.base(old['project_id'])==project and old['project_id'], 'migration requires review')
            pid = old['project_id']
        else:
            check(not rid, 'unknown ID, rebuild index before retrying')
            pid = None
            if project:
                if project.is_dir() and os.access(project,os.W_OK) and not (project/'.sessions').is_symlink() and (not (project/'.sessions').exists() or os.access(project/'.sessions',os.W_OK) and (project/'.sessions').is_dir()):
                    pid=next((p for p in self.projects if self.base(p)==project),str(uuid.uuid4()))
                    self.projects.setdefault(pid,dict(id=pid,name=project.name,root=str(project),session_dir='.sessions',aliases=[],status='active'))
                else:
                    data['classification_pending']=True
                    data.setdefault('extensions',{})['intended_project']=str(project)
        title, summary, body = [data.pop(k).strip() for k in ['title','summary','body']]
        check(title and summary and body and '\n' not in title,'title, summary and body required')
        content = f'\n# {title}\n\n> {summary}\n\n{body}\n'
        now=dt.datetime.now().astimezone().isoformat(timespec='microseconds')
        candidates=data.pop('candidates',[])
        check(isinstance(candidates,list) and set(candidates)<=set(CHANNELS),'unknown processing channel')
        processing={k:'pending' if k in candidates else 'not_applicable' for k in CHANNELS}
        if old:
            for k,v in old['processing'].items():
                if v!='not_applicable':
                    processing[k]=v
        allowed='started_at ended_at related_projects classification_pending category tags status disposition new_session value value_reason disposition_reason outputs has_open_tasks content_potential privacy sanitized cost extensions'.split()
        check(set(data)<=set(allowed),'unrecognized or reserved input key')
        defaults=dict(started_at=None,ended_at=None,related_projects=[],classification_pending=False,category=None,tags=[],new_session=False,outputs=[],has_open_tasks=False,content_potential='none',privacy='private',cost={},extensions={})
        if old:
            check(not (old['privacy']=='restricted' and data.get('privacy','restricted')!='restricted'), 'review visibility before changing restricted report')
            if 'extensions' in data:
                data['extensions'] = {**old['extensions'], **data['extensions']}
        meta = dict(old or defaults)
        meta.update(data)
        meta.update(schema_version='1.0',id=old['id'] if old else str(uuid.uuid4()),title=title,summary=summary,source=src,project_id=pid,processing=processing,has_output=bool(meta['outputs']),body_hash=digest(content))
        if not old:
            meta.update(created_at=now,updated_at=now,revision=1,processing_history=[],disposition_applied=False,publication_ready=False)
        validate(meta,SCHEMA)
        check(meta['value_reason'].strip() and meta['disposition_reason'].strip() and meta['sanitized'], 'review privacy and give reasons')
        check(meta['disposition']!='delete' or (src['completeness']=='full' and not meta['has_open_tasks'] and not meta['new_session'] and not candidates and not any(v in ('pending','processing','failed') for v in processing.values()) and meta['status'] not in ('blocked','partial','paused') and meta['value']<=2),'unsafe deletion recommendation')
        for name in ['started_at','ended_at']:
            if meta[name] is not None:
                check(dt.datetime.fromisoformat(meta[name].replace('Z','+00:00')).tzinfo is not None,'timestamps require timezone')
        if old and old!=meta:
            meta.update(revision=old['revision']+1,updated_at=now,publication_ready=False)
            if meta['disposition']!=old['disposition']:
                meta['disposition_applied']=False
        if not old:
            day=(meta['started_at'] or now)[:10]
            slug='restricted' if meta['privacy']=='restricted' else re.sub(r'[^\w-]+','_',title)[:48].strip('_') or 'session'
            prefix='.sessions' if pid else 'inbox/'+day[:4]+'/'+day[5:7]
            loc=dict(scope='project' if pid else 'global',project_id=pid,path=f"{prefix}/{day}_{slug}_{meta['id'][:8]}.md")
            path=self.locate(loc)
            check(not path.exists(),'filename collision')
        text=report(meta,content)
        check(not SECRET.search(text),'sensitive report, review before saving')
        row=entry(meta,loc,digest(text))
        return path, text, row, old == meta


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['preview','save','validate','rebuild'])
    parser.add_argument('--root',default=os.environ.get('SESSION_RETURN_HOME','~/Session-Return'))
    parser.add_argument('--project',help='existing private project directory')
    parser.add_argument('--input',help='JSON file, defaults to stdin')
    parser.add_argument('--report',help='Markdown file for validate')
    args=parser.parse_args()
    root=Path(args.root).expanduser().resolve()
    project=Path(args.project).expanduser().resolve() if args.project else None
    if args.action=='validate':
        check(args.report,'--report required')
        m,_,_=read_report(Path(args.report))
        return dict(return_status='success', id=m['id'],revision=m['revision'])
    check(not (root/'index').is_symlink(), 'index may not be a symlink')
    if args.action=='rebuild':
        with lock(root/'index'):
            return Catalog(root,True).rebuild()
    data=json.loads(Path(args.input).read_text('utf-8') if args.input else sys.stdin.read())
    if args.action=='preview':
        path,text,row,_=Catalog(root).prepare(data,project)
        return dict(return_status='preview', path=str(path), markdown=text, record=row)
    with lock(root/'index'):
        cat=Catalog(root)
        if not cat.index.exists() and ((root/'inbox').exists() or cat.registry.exists() or (project and (project/'.sessions').exists())):
            raise ValueError('missing index, run rebuild before saving')
        path,text,row,unchanged=cat.prepare(data,project)
        result=dict(path=str(path),index=str(cat.index),id=row['id'],revision=row['revision'],unchanged=unchanged,classification_pending=row['classification_pending'])
        if not unchanged:
            if row['project_id']:
                registry=dumps(dict(schema_version='1.0',projects=list(cat.projects.values())))+'\n'
                if not cat.registry.exists() or cat.registry.read_text('utf-8')!=registry:
                    atomic(cat.registry,registry)
            atomic(path,text)
        try:
            m,_,h=read_report(path)
            check(entry(m,row['location'],h)==row,'report verification failed')
            if not unchanged:
                cat.rows[row['id']]=row
                cat.commit()
            check(Catalog(root).rows[row['id']]==row,'index verification failed')
        except (OSError,ValueError,KeyError,TypeError):
            return dict(result,return_status='partial',error='report saved, verify it and rebuild index')
        return dict(result,return_status='success')


if __name__=='__main__':
    try:
        result=main()
    except (ValueError,TypeError,KeyError,OSError,AttributeError) as exc:
        message=str(exc) if type(exc) is ValueError else type(exc).__name__
        result=dict(return_status='failed',error=message)
    print(dumps(result))
    sys.exit(0 if result['return_status'] in ('preview','success') else 2)
