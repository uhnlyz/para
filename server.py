"""Local-only companion server for Пара. No credentials persisted to disk."""
import asyncio
import base64
import hashlib
import logging
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from pymirea import Config, MireaAuth, configure, pulse_session_needs_login
from pymirea.grades import MireaGrades
from pymirea.crypto import get_crypto

configure(Config(session_keys=base64.b64encode(secrets.token_bytes(32)).decode()))
crypto = get_crypto()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
BASE = Path(__file__).resolve().parent
sessions = {}
pending = {}
lock = asyncio.Lock()
COOKIE = 'para_local_session'
ORIGINS = {'http://127.0.0.1:8765', 'http://localhost:8765'}
logging.getLogger('pymirea').setLevel(logging.CRITICAL)
logging.getLogger('httpx').setLevel(logging.CRITICAL)

@app.middleware('http')
async def local_only(request: Request, call_next):
    if request.headers.get('host') not in {'127.0.0.1:8765', 'localhost:8765'}:
        return JSONResponse({'detail': 'Доступ только с локального компьютера.'}, 403)
    if request.url.path.startswith('/api/'):
        if request.headers.get('x-para-client') != 'local-v1' or request.headers.get('origin') not in (None, *ORIGINS):
            return JSONResponse({'detail': 'Недопустимый источник запроса.'}, 403)
        if request.method == 'POST' and request.headers.get('origin') not in ORIGINS:
            return JSONResponse({'detail': 'Недопустимый источник запроса.'}, 403)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Content-Security-Policy'] = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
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

def account_for(login):
    canonical = login.strip().lower()
    if '@' not in canonical:
        canonical += '@edu.mirea.ru'
    return {'id': hashlib.sha256(canonical.encode()).hexdigest()[:32], 'label': canonical}

def issue(request, response, login, tokens):
    old = request.cookies.get(COOKIE)
    sessions.pop(old, None)
    sid = secrets.token_urlsafe(32)
    account = account_for(login)
    sessions[sid] = {'account': account, 'tokens': crypto.encrypt_session(tokens), 'expires': time.monotonic() + 86400}
    response.set_cookie(COOKIE, sid, httponly=True, samesite='strict', max_age=86400, path='/')
    return {'need_otp': False, 'account': account}

def session(request):
    sid = request.cookies.get(COOKIE)
    s = sessions.get(sid)
    if s and s['expires'] <= time.monotonic():
        sessions.pop(sid, None)
        return None
    return s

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
    return {'account': s['account'] if s else None}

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
async def schedule(request: Request):
    async with lock:
        s = session(request)
        if not s:
            raise HTTPException(401, 'Войди в аккаунт.')
        cookies = crypto.decrypt_session(s['tokens'])
        if not cookies:
            raise HTTPException(401, 'Сессия истекла.')
        grades = MireaGrades(session_cookies=cookies)
        try:
            result = await grades.get_schedule(days=14)
            s['tokens'] = crypto.encrypt_session(grades.session_cookies)
            if pulse_session_needs_login(grades.session_cookies):
                sessions.pop(request.cookies.get(COOKIE), None)
                raise HTTPException(401, 'Сессия МИРЭА истекла. Войди снова.')
            if not result.success:
                raise HTTPException(502, 'Пульс не вернул полное расписание. Попробуй обновить позже.')
            lessons = {}
            for l in result.lessons or []:
                if not l.start_epoch:
                    continue
                # No upstream lesson ID is exposed by this library. Use a deterministic key.
                key = '|'.join(map(str, (int(l.start_epoch), l.name, l.lesson_type, l.subgroup)))
                ident = hashlib.sha256(key.encode()).hexdigest()[:32]
                lessons[ident] = {'id': ident, 'name': l.name, 'type': l.lesson_type,
                                  'teacher': l.teacher, 'room': l.room, 'subgroup': l.subgroup,
                                  'start': l.start_epoch, 'end': l.end_epoch}
            return {'lessons': sorted(lessons.values(), key=lambda l: l['start']), 'updated': datetime.now(timezone.utc).isoformat()}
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
        cookies = crypto.decrypt_session(s['tokens'])
        if not cookies:
            raise HTTPException(401, 'Сессия истекла.')
        grades = MireaGrades(session_cookies=cookies)
        try:
            result = await grades.get_grades()
            s['tokens'] = crypto.encrypt_session(grades.session_cookies)
            if pulse_session_needs_login(grades.session_cookies):
                sessions.pop(request.cookies.get(COOKIE), None)
                raise HTTPException(401, 'Сессия МИРЭА истекла. Войди снова.')
            if not result.success:
                raise HTTPException(502, 'Пульс не вернул баллы. Попробуй обновить позже.')
            fields = ('name', 'discipline_id', 'current_control', 'current_control_max',
                      'semester_control', 'semester_control_max', 'attendance', 'attendance_max',
                      'attendance_max_possible', 'achievements', 'achievements_max',
                      'additional', 'additional_max', 'total', 'total_max')
            subjects = [{field: getattr(subject, field, None) for field in fields}
                        for subject in (result.subjects or [])]
            # pymirea 0.5.1 does not expose a forecast or individual control works.
            # Do not infer either from aggregate BRS scores.
            return {'subjects': subjects, 'semester': result.semester,
                    'updated': datetime.now(timezone.utc).isoformat()}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, 'Не удалось получить дисциплины из МИРЭА.') from None
        finally:
            await grades.close()

@app.post('/api/logout')
async def logout(request: Request, response: Response):
    async with lock:
        sessions.pop(request.cookies.get(COOKIE), None)
        response.delete_cookie(COOKIE, path='/')
    return {'ok': True}

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8765, access_log=False, log_level='warning')
