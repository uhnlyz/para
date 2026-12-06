"""Account-scoped storage. No Pulse passwords, OTPs or cookies on disk."""
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

DATA = Path(os.environ.get('PARA_DATA_DIR', Path(__file__).resolve().parent / 'data'))
DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
DB = DATA / 'planner.sqlite3'
EMPTY = {'profile': {}, 'forecast': {}, 'controls': {}}

def db():
    c = sqlite3.connect(DB, timeout=10)
    c.execute('CREATE TABLE IF NOT EXISTS planner (account TEXT PRIMARY KEY, rev INTEGER NOT NULL, state TEXT NOT NULL)')
    c.execute('CREATE TABLE IF NOT EXISTS planner_history (account TEXT NOT NULL, rev INTEGER NOT NULL, state TEXT NOT NULL, saved REAL NOT NULL, PRIMARY KEY(account, rev))')
    c.execute('CREATE TABLE IF NOT EXISTS sessions (sid TEXT PRIMARY KEY, account TEXT NOT NULL, expires REAL NOT NULL)')
    return c

def digest(sid):
    return hashlib.sha256(sid.encode()).hexdigest()

def create_session(sid, account, ttl):
    with db() as c:
        c.execute('DELETE FROM sessions WHERE expires <= ?', (time.time(),))
        c.execute('INSERT INTO sessions VALUES (?,?,?)', (digest(sid), json.dumps(account), time.time()+ttl))

def get_session(sid):
    if not sid or len(sid)>128: return None
    with db() as c:
        row = c.execute('SELECT account FROM sessions WHERE sid=? AND expires>?', (digest(sid),time.time())).fetchone()
        return json.loads(row[0]) if row else None

def remove_session(sid):
    if sid:
        with db() as c: c.execute('DELETE FROM sessions WHERE sid=?', (digest(sid),))

def read_state(c, account):
    row = c.execute('SELECT rev,state FROM planner WHERE account=?',(account,)).fetchone()
    return {'revision':row[0], 'state':json.loads(row[1])} if row else {'revision':0,'state':EMPTY}

def exchange(account, revision, state):
    """Atomic compare-and-swap. Conflicts return current state without overwriting it."""
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        current=read_state(c,account)
        if revision != current['revision']:
            return {**current, 'conflict':True}
        if state != current['state']:
            if current['revision']>0:
                c.execute('INSERT OR IGNORE INTO planner_history VALUES (?,?,?,?)',(account,current['revision'],json.dumps(current['state'],ensure_ascii=False),time.time()))
                c.execute('DELETE FROM planner_history WHERE account=? AND rev < ?',(account,current['revision']-29))
            current={'revision':revision+1,'state':state}
            c.execute('INSERT INTO planner VALUES (?,?,?) ON CONFLICT(account) DO UPDATE SET rev=excluded.rev,state=excluded.state', (account,current['revision'],json.dumps(state,ensure_ascii=False,separators=(',',':'))))
        return {**current,'conflict':False}

def backup_database():
    """One SQLite-consistent backup per day, excluding any session tokens in the copy."""
    if not DB.exists(): return
    folder=DATA/'backups'; folder.mkdir(exist_ok=True)
    target=folder/('planner-'+time.strftime('%Y-%m-%d')+'.sqlite3')
    if target.exists(): return
    with sqlite3.connect(DB) as source, sqlite3.connect(target) as dest:
        source.backup(dest)
        dest.execute('DROP TABLE IF EXISTS sessions')
    for old in sorted(folder.glob('planner-*.sqlite3'))[:-14]: old.unlink()

def read_sdo(account):
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS sdo_cache (account TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        row=c.execute('SELECT payload FROM sdo_cache WHERE account=?',(account,)).fetchone()
        return json.loads(row[0]) if row else None

def write_sdo(account,payload):
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS sdo_cache (account TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        c.execute('INSERT INTO sdo_cache VALUES (?,?) ON CONFLICT(account) DO UPDATE SET payload=excluded.payload',(account,json.dumps(payload,ensure_ascii=False)))
