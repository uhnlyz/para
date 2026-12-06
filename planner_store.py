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
            current={'revision':revision+1,'state':state}
            c.execute('INSERT INTO planner VALUES (?,?,?) ON CONFLICT(account) DO UPDATE SET rev=excluded.rev,state=excluded.state', (account,current['revision'],json.dumps(state,ensure_ascii=False,separators=(',',':'))))
        return {**current,'conflict':False}
