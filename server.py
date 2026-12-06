"""Local-only companion server for Пара. No credentials persisted to disk."""
import asyncio
import hashlib
import logging
import os
import json
from urllib.parse import urlsplit
import planner_store as store
import sdo

try:
    store.backup_database()
except Exception:
    logging.getLogger(__name__).warning("Could not create database backup")
import secrets
import time
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from pymirea import Config, MireaAuth, configure, pulse_session_needs_login
from pymirea.grades import MireaGrades
from cryptography.fernet import Fernet, InvalidToken

# Pulse cookies are kept in process memory only. Use a valid Fernet key
# directly, rather than relying on pymirea's key parsing for this cache.
_session_key = Fernet.generate_key()
configure(Config(session_keys=_session_key.decode('ascii')))

class MemorySessionCrypto:
    def __init__(self, key):
        self._fernet = Fernet(key)

    def encrypt_session(self, cookies):
        payload = json.dumps(cookies, ensure_ascii=False, separators=(',', ':'))
        return self._fernet.encrypt(payload.encode('utf-8')).decode('ascii')

    def decrypt_session(self, token):
        if not token:
            return None
        try:
            payload = self._fernet.decrypt(token.encode('ascii'))
            value = json.loads(payload.decode('utf-8'))
        except (InvalidToken, ValueError, TypeError, AttributeError):
            return None
        return value if isinstance(value, dict) else None

crypto = MemorySessionCrypto(_session_key)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
BASE = Path(__file__).resolve().parent
sessions = {}
pending = {}
lock = asyncio.Lock()
COOKIE = 'para_local_session'
ORIGINS = {'http://127.0.0.1:8765', 'http://localhost:8765'}
remote = os.environ.get('PARA_ORIGIN', '').strip().rstrip('/')
origin_file = BASE / 'phone-origin.txt'
if not remote and origin_file.exists():
    remote = origin_file.read_text(encoding='utf-8-sig').strip().rstrip('/')
if remote:
    u = urlsplit(remote)
    if u.scheme != 'https' or not u.hostname or u.path or u.query or u.fragment or u.username or u.password:
        raise ValueError('phone-origin.txt must contain an HTTPS origin, without path.')
    ORIGINS.add(remote)
HOSTS = {urlsplit(o).netloc for o in ORIGINS}
TTL = 30 * 86400
logging.getLogger('pymirea').setLevel(logging.CRITICAL)
logging.getLogger('httpx').setLevel(logging.CRITICAL)

@app.middleware('http')
async def local_only(request: Request, call_next):
    if request.headers.get('host') not in HOSTS:
        return JSONResponse({'detail': 'Адрес не разрешён. Проверь phone-origin.txt.'}, 403)
    if request.url.path.startswith('/api/'):
        if request.headers.get('x-para-client') != 'local-v1' or request.headers.get('origin') not in (None, *ORIGINS):
            return JSONResponse({'detail': 'Недопустимый источник запроса.'}, 403)
        if request.method == 'POST' and request.headers.get('origin') not in {o for o in ORIGINS if urlsplit(o).netloc == request.headers.get('host')}:
            return JSONResponse({'detail': 'Недопустимый источник запроса.'}, 403)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Content-Security-Policy'] = "default-src 'none'; script-src 'self' 'unsafe-inline'; worker-src 'self'; manifest-src 'self'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    return response

class Login(BaseModel):
    login: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=512)

class Otp(BaseModel):
    challenge_id: str = Field(max_length=100)
    code: str = Field(min_length=1, max_length=32)

@app.get('/')
async def home():
    return FileResponse(BASE / 'index.html')

@app.get('/manifest.webmanifest')
@app.get('/sw.js')
@app.get('/icon-192.png')
@app.get('/icon-512.png')
async def assets(request: Request):
    return FileResponse(BASE / request.url.path[1:])

def account_for(login):
    canonical = login.strip().lower()
    if '@' not in canonical:
        canonical += '@edu.mirea.ru'
    return {'id': hashlib.sha256(canonical.encode()).hexdigest()[:32], 'label': canonical}

def issue(request, response, login, tokens):
    old = request.cookies.get(COOKIE)
    sessions.pop(old, None)
    store.remove_session(old)
    sid = secrets.token_urlsafe(32)
    account = account_for(login)
    sessions[sid] = {'account': account, 'tokens': crypto.encrypt_session(tokens), 'expires': time.monotonic() + 86400}
    store.create_session(sid, account, TTL)
    response.set_cookie(COOKIE, sid, httponly=True, secure=request.headers.get('host') == urlsplit(remote).netloc if remote else False, samesite='strict', max_age=TTL, path='/')
    return {'need_otp': False, 'account': account, 'pulse_ready': True}

def session(request):
    sid = request.cookies.get(COOKIE)
    account = store.get_session(sid)
    if not account:
        return None
    s = sessions.get(sid)
    if s and s['expires'] > time.monotonic():
        return s
    sessions.pop(sid, None)
    return {'account': account, 'tokens': None}

async def prune():
    now = time.monotonic()
    for key in list(pending):
        if pending[key]['expires'] <= now:
            p = pending.pop(key)
            await p['auth'].close()
    for key in list(sessions):
        if sessions[key]['expires'] <= now:
            sessions.pop(key, None)

@app.get('/api/status')
async def status(request: Request):
    s = session(request)
    return {'account': s['account'] if s else None, 'pulse_ready': bool(s and s.get('tokens'))}

@app.post('/api/login')
async def login(body: Login, request: Request, response: Response):
    async with lock:
        await prune()
        if len(pending) >= 5:
            raise HTTPException(429, 'Слишком много попыток входа. Повтори через несколько минут.')
        auth = MireaAuth()
        retain = False
        try:
            user = body.login.strip()
            if not user:
                raise HTTPException(400, 'Введи логин.')
            result = await auth.login(user, body.password)
            if result.challenge:
                cid = secrets.token_urlsafe(32)
                pending[cid] = {'auth': auth, 'challenge': result.challenge, 'login': user, 'expires': time.monotonic() + 600, 'attempts': 0}
                retain = True
                return {'need_otp': True, 'challenge_id': cid}
            if not result.success or not result.tokens:
                raise HTTPException(401, 'Не удалось войти в МИРЭА. Проверь логин и пароль, доступность Пульса и способ подтверждения.')
            return issue(request, response, user, result.tokens)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, 'Ошибка соединения с МИРЭА. Попробуй позже.') from None
        finally:
            if not retain:
                await auth.close()

@app.post('/api/otp')
async def otp(body: Otp, request: Request, response: Response):
    async with lock:
        await prune()
        p = pending.pop(body.challenge_id, None)
        if not p:
            raise HTTPException(400, 'Запрос подтверждения истёк. Нажми «Начать заново».')
        auth = p['auth']
        retain = False
        try:
            result = await auth.complete_2fa(p['challenge'], body.code.strip())
            if result.challenge and p['attempts'] < 4:
                cid = secrets.token_urlsafe(32)
                p.update(challenge=result.challenge, attempts=p['attempts'] + 1)
                pending[cid] = p
                retain = True
                return {'need_otp': True, 'challenge_id': cid, 'message': 'МИРЭА запрашивает код снова. Проверь его и повтори ввод.'}
            if not result.success or not result.tokens:
                raise HTTPException(401, 'Код не принят или истёк. Нажми «Начать заново».')
            return issue(request, response, p['login'], result.tokens)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, 'Не удалось подтвердить вход. Начни заново.') from None
        finally:
            if not retain:
                await auth.close()

@app.get('/api/schedule')
async def schedule(request: Request, start: date | None = None):
    async with lock:
        s = session(request)
        if not s:
            raise HTTPException(401, 'Войди в аккаунт.')
        if not s.get('tokens'):
            raise HTTPException(428, 'Подтверди вход в Пульс для обновления расписания и баллов.')
        cookies = crypto.decrypt_session(s['tokens'])
        if not cookies:
            raise HTTPException(428, 'Сессия Пульса истекла. Подключи Пульс снова.')
        grades = MireaGrades(session_cookies=cookies)
        try:
            first_day = start or datetime.now(ZoneInfo("Europe/Moscow")).date()
            first_day -= timedelta(days=first_day.weekday())
            # Track each day separately: a failed day must not discard the week.
            lessons = {}
            covered = []
            errors = {}
            for offset in range(7):
                day = first_day + timedelta(days=offset)
                key_day = day.isoformat()
                try:
                    result = await grades.get_schedule(days=1, start_date=day)
                except Exception:
                    errors[key_day] = 'Ошибка запроса к Пульсу'
                    continue
                s['tokens'] = crypto.encrypt_session(grades.session_cookies)
                if pulse_session_needs_login(grades.session_cookies):
                    sessions.pop(request.cookies.get(COOKIE), None)
                    raise HTTPException(428, 'Сессия Пульса истекла. Подключи Пульс снова.')
                if not result.success:
                    errors[key_day] = 'Пульс не вернул расписание'
                    continue
                covered.append(key_day)
                for l in result.lessons or []:
                    if not l.start_epoch:
                        continue
                    lesson_date = datetime.fromtimestamp(l.start_epoch, ZoneInfo('Europe/Moscow')).date()
                    if lesson_date != day:
                        continue
                    # Preserve the previous lesson ID format and existing task links.
                    key = '|'.join(map(str, (int(l.start_epoch), l.name, l.lesson_type, l.subgroup)))
                    ident = hashlib.sha256(key.encode()).hexdigest()[:32]
                    lessons[ident] = {'id': ident, 'name': l.name, 'type': l.lesson_type,
                                      'teacher': l.teacher, 'room': l.room, 'subgroup': l.subgroup,
                                      'start': l.start_epoch, 'end': l.end_epoch}
            if not covered:
                raise HTTPException(502, 'Пульс не вернул ни одного дня этой недели. Повтори загрузку позже.')
            return {'lessons': sorted(lessons.values(), key=lambda l: l['start']),
                    'updated': datetime.now(timezone.utc).isoformat(), 'from': first_day.isoformat(),
                    'through': (first_day + timedelta(days=6)).isoformat(),
                    'covered_days': covered, 'errors': errors}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, 'Не удалось получить расписание из МИРЭА.') from None
        finally:
            await grades.close()

@app.get('/api/disciplines')
async def disciplines(request: Request):
    """Read-only current-semester BRS data, using the existing Pulse session."""
    async with lock:
        s = session(request)
        if not s:
            raise HTTPException(401, 'Войди в аккаунт.')
        if not s.get('tokens'):
            raise HTTPException(428, 'Подтверди вход в Пульс для обновления расписания и баллов.')
        cookies = crypto.decrypt_session(s['tokens'])
        if not cookies:
            raise HTTPException(428, 'Сессия Пульса истекла. Подключи Пульс снова.')
        grades = MireaGrades(session_cookies=cookies)
        try:
            result = await grades.get_grades()
            s['tokens'] = crypto.encrypt_session(grades.session_cookies)
            if pulse_session_needs_login(grades.session_cookies):
                sessions.pop(request.cookies.get(COOKIE), None)
                raise HTTPException(428, 'Сессия Пульса истекла. Подключи Пульс снова.')
            if not result.success:
                raise HTTPException(502, 'Пульс не вернул баллы. Попробуй обновить позже.')
            fields = ('name', 'discipline_id', 'current_control', 'current_control_max',
                      'semester_control', 'semester_control_max', 'attendance', 'attendance_max',
                      'attendance_max_possible', 'achievements', 'achievements_max',
                      'additional', 'additional_max', 'total', 'total_max')
            subjects = [{field: getattr(subject, field, None) for field in fields}
                        for subject in (result.subjects or [])]
            # The pinned library only exposes aggregate scores. Do not invent works.
            # A future compatible client can supply explicit named control items.
            for source, target in zip(result.subjects or [], subjects):
                raw_items = getattr(source, 'control_items', None)
                if isinstance(raw_items, (list, tuple)):
                    items = []
                    for item in raw_items:
                        read = item.get if isinstance(item, dict) else lambda k: getattr(item, k, None)
                        name = read('name')
                        if isinstance(name, str) and name.strip():
                            items.append({'name': name, 'score': read('score'), 'max': read('max')})
                    target['control_items'] = items
                forecast = getattr(source, 'forecast', None)
                if isinstance(forecast, str):
                    target['forecast'] = forecast
            return {'subjects': subjects, 'semester': result.semester,
                    'updated': datetime.now(timezone.utc).isoformat()}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, 'Не удалось получить дисциплины из МИРЭА.') from None
        finally:
            await grades.close()

class PlannerSync(BaseModel):
    account_id: str = Field(max_length=32)
    revision: int = Field(ge=-1)
    state: dict

@app.post('/api/planner')
async def planner(body: PlannerSync, request: Request):
    s = session(request)
    if not s or s['account']['id'] != body.account_id:
        raise HTTPException(401, 'Войди в тот же аккаунт, чтобы синхронизировать задачи.')
    state = body.state
    if set(state) != {'profile','forecast','controls'} or any(not isinstance(v,dict) for v in state.values()):
        raise HTTPException(422,'Неверный формат данных планера.')
    if len(json.dumps(state,ensure_ascii=False).encode()) > 2_000_000:
        raise HTTPException(413,'Слишком большой объём данных планера.')
    for lid, e in state['profile'].items():
        if not isinstance(e,dict) or not isinstance(e.get('tasks',{}),dict):
            raise HTTPException(422,'Неверный формат пары.')
        for tid,t in e.get('tasks',{}).items():
            if not isinstance(t,dict) or not isinstance(t.get('text'),str) or not isinstance(t.get('done'),bool):
                raise HTTPException(422,'Неверный формат задачи.')
    for key in ('forecast','controls'):
        if any(not isinstance(v,str) for v in state[key].values()):
            raise HTTPException(422,'Неверный формат заметки.')
    return store.exchange(s['account']['id'],body.revision,state)

@app.post('/api/logout')
async def logout(request: Request, response: Response):
    async with lock:
        active = session(request)
        if active:
            aid = active['account']['id']
            sdo_jobs.pop(aid, None)
            sdo_sessions.pop(aid, None)
            sdo_accounts.pop(aid, None)
        sessions.pop(request.cookies.get(COOKIE), None)
        store.remove_session(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path='/')
    return {'ok': True}

# SDO browser sessions are bound to a verified account, kept only in memory.
sdo_sessions = {}
sdo_jobs = {}
sdo_accounts = {}
sdo_loop = None

def sdo_account(request):
    s=session(request)
    if not s: raise HTTPException(401,'Сначала войди в аккаунт Пульса.')
    return s['account']

@app.get('/api/sdo')
async def sdo_status(request: Request):
    a=sdo_account(request); aid=a['id']; job=sdo_jobs.get(aid,{})
    return {'ready':aid in sdo_sessions,'busy':job.get('busy',False),'error':job.get('error',''), 'progress':job.get('progress',''), 'data':store.read_sdo(aid)}

async def sdo_worker(a, interactive):
    aid=a['id']; job=sdo_jobs[aid]
    try:
        def report(message):
            job['progress']=message
        result, state=await asyncio.to_thread(sdo.read_session,a['label'],None if interactive else sdo_sessions[aid],report)
        # Do not publish a result if the account disconnected in the meantime.
        if sdo_jobs.get(aid) is not job: return
        previous=store.read_sdo(aid)
        stamp=result['updated']
        old_items={(c['id'],x['id']):x for c in (previous or {}).get('courses',[]) for x in c.get('items',[])}
        for c in result['courses']:
            for x in c.get('items',[]):
                old=old_items.get((c['id'],x['id']))
                if old is not None:
                    if old.get('first_seen'): x['first_seen']=old['first_seen']
                    if old.get('grade_seen'): x['grade_seen']=old['grade_seen']
                    if x.get('status')=='graded' and (old.get('status')!='graded' or x.get('grade')!=old.get('grade')): x['grade_seen']=stamp
                elif previous is not None: x['first_seen']=stamp
        store.write_sdo(aid,result)
        sdo_sessions[aid]=state
        sdo_accounts[aid]=a
    except sdo.SdoError as e:
        if sdo_jobs.get(aid) is job:
            job['error']=str(e)
            if 'истекла' in str(e) or interactive: sdo_sessions.pop(aid,None)
    except Exception as exc:
        if sdo_jobs.get(aid) is job: job['error']='Не удалось прочитать СДО на этапе: '+job.get('progress','запуск')+' ('+type(exc).__name__+'). Проверь доступность портала и попробуй снова.'
    finally:
        job['busy']=False
        job['finished']=time.monotonic()

@app.post('/api/sdo/connect')
async def sdo_connect(request: Request):
    a=sdo_account(request); aid=a['id']
    # Interactive browser login must be initiated on the host computer, not remotely.
    if request.headers.get('host') not in ('127.0.0.1:8765','localhost:8765'):
        raise HTTPException(403,'Первое подключение СДО выполни на компьютере, где запущен сервер.')
    if sdo_jobs.get(aid,{}).get('busy'): return {'busy':True}
    if any(j.get('busy') for j in sdo_jobs.values()): raise HTTPException(429,'СДО уже обновляется. Повтори позже.')
    sdo_jobs[aid]={'busy':True,'error':''}
    asyncio.create_task(sdo_worker(a,True))
    return {'busy':True}

@app.post('/api/sdo/refresh')
async def sdo_refresh(request: Request):
    a=sdo_account(request); aid=a['id']
    if sdo_jobs.get(aid,{}).get('busy'): return {'busy':True}
    if aid not in sdo_sessions: raise HTTPException(428,'Подключи СДО заново на компьютере.')
    if any(j.get('busy') for j in sdo_jobs.values()): raise HTTPException(429,'СДО уже обновляется. Повтори позже.')
    sdo_jobs[aid]={'busy':True,'error':''}
    asyncio.create_task(sdo_worker(a,False))
    return {'busy':True}

@app.post('/api/sdo/disconnect')
async def sdo_disconnect(request: Request):
    a=sdo_account(request); aid=a['id']
    if sdo_jobs.get(aid,{}).get('busy'): raise HTTPException(409,'Дождись завершения чтения СДО.')
    sdo_jobs.pop(aid,None); sdo_sessions.pop(aid,None); sdo_accounts.pop(aid,None)
    return {'ok':True}

async def refresh_sdo_periodically():
    while True:
        await asyncio.sleep(30)
        if any(j.get('busy') for j in sdo_jobs.values()): continue
        for aid,a in list(sdo_accounts.items()):
            if aid not in sdo_sessions: continue
            if time.monotonic()-sdo_jobs.get(aid,{}).get('finished',0)<900: continue
            sdo_jobs[aid]={'busy':True,'error':''}
            asyncio.create_task(sdo_worker(a,False))
            break

@app.on_event('startup')
async def start_sdo_loop():
    global sdo_loop
    sdo_loop=asyncio.create_task(refresh_sdo_periodically())

@app.on_event('shutdown')
async def stop_sdo_loop():
    if sdo_loop: sdo_loop.cancel()

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8765, access_log=False, log_level='warning')
