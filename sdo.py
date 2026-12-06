"""Read-only Moodle connector. SSO is performed by the student in a real browser.
No password/OTP is collected. Browser cookies are retained only in server memory.
"""
import re, time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit, parse_qs
from bs4 import BeautifulSoup

BASE = 'https://online-edu.mirea.ru'
class SdoError(Exception): pass

def clean(x): return ' '.join(str(x or '').split())
def safe_url(href):
    url = urljoin(BASE+'/', href or '')
    u = urlsplit(url)
    return url if u.scheme == 'https' and u.netloc == 'online-edu.mirea.ru' else ''
def soup(html): return BeautifulSoup(html, 'html.parser')
def percent(v):
    m = re.search(r'(?<!\d)(\d{1,3}(?:[.,]\d+)?)\s*%', v or '')
    if m:
        n = float(m[1].replace(',', '.'))
        if 0 <= n <= 100: return n

def tk_name(name):
    return bool(re.search(r'текущ\w*\s+контрол\w*|(?<!\w)тк(?!\w)', name, re.I))

def grade_rows(html):
    """Use actual Moodle user-report column headings, never infer TK from course progress."""
    doc = soup(html); rows=[]; tk=None; label=None
    for table in doc.select('table.user-grade, table.generaltable, table#user-grade'):
        heads = [clean(x.get_text(' ',strip=True)).lower() for x in table.select('thead tr:last-child th')]
        for tr in table.select('tbody tr'):
            cells=tr.find_all(['td','th'],recursive=False)
            if not cells: continue
            namecell=tr.select_one('.itemname, .column-itemname, th.item, th[scope=row]') or cells[0]
            name=clean(namecell.get_text(' ',strip=True))
            if not name: continue
            def col(cls, words):
                x=tr.select_one(cls)
                if x: return clean(x.get_text(' ',strip=True))
                for i,h in enumerate(heads):
                    if h in words and i < len(cells): return clean(cells[i].get_text(' ',strip=True))
                return ''
            grade=col('.column-grade, .grade', {'оценка','балл','grade'})
            rng=col('.column-range, .range', {'диапазон','range'})
            pct=col('.column-percentage, .percentage', {'процент','проценты','percentage','%'} )
            feedback=col('.column-feedback, .feedback', {'отзыв','комментарий','feedback'})
            if not (grade or rng or pct or feedback): continue
            rows.append({'name':name,'grade':grade,'range':rng,'percentage':pct,'feedback':feedback})
            # Prefer explicit category total, never an individual assignment with TK in its title.
            if tk_name(name) and (re.search(r'итог|выполнен|total|процент|^тк$',name,re.I) or name.lower()=='текущий контроль'):
                val=percent(pct)
                if val is None: val=percent(grade)
                if val is None and re.search(r'процент|%',name,re.I) and re.fullmatch(r'\d{1,3}(?:[.,]\d+)?',grade):
                    val=percent(grade+'%')
                if val is not None: tk,label=val,name
    if tk is None:
        for el in doc.select('p, li, div, span, td'):
            text=clean(el.get_text(' ',strip=True))
            if len(text)<150 and re.search(r'(?:%|процент)\s*выполнения\s*(?:тк|текущего контроля)|выполнени[ея]\s*(?:тк|текущего контроля)',text,re.I):
                val=percent(text)
                if val is not None: tk,label=val,text; break
    return rows,tk,label


def course_modules(html):
    doc=soup(html); out={}
    for a in doc.select('a[href]'):
        url=safe_url(a.get('href')); u=urlsplit(url)
        m=re.fullmatch(r'/mod/([a-z_]+)/view\.php',u.path)
        ids=parse_qs(u.query).get('id',[])
        if not m or not ids or not ids[0].isdigit(): continue
        kind=m[1]; ident=ids[0]; n=a.select_one('.instancename, .activityname')
        name=clean((n or a).get_text(' ',strip=True))
        name=re.sub(r'\s+(?:Задание|Тест|Файл|Папка|Лекция|Страница|Гиперссылка|Assignment|Quiz|File)$','',name,flags=re.I)
        if not name or ident in out: continue
        out[ident]={'id':ident,'kind':kind,'name':name,'url':url,'status':'unknown','due':None,'grade':'','feedback':''}
    return list(out.values())

def detail(html, item):
    doc=soup(html); tables=doc.select('table'); text=clean(doc.get_text(' ',strip=True))
    for tr in doc.select('tr'):
        cells=tr.find_all(['th','td'],recursive=False)
        if len(cells)<2: continue
        key=clean(cells[0].get_text(' ',strip=True)).lower(); val=clean(cells[1].get_text(' ',strip=True))
        if 'статус ответа' in key or 'состояние ответа' in key or 'submission status' in key or 'статус представления' in key or 'статус сдачи' in key:
            item['status_label']=val
            if re.search(r'не (?:сдан|отправлен|представлен)|нет (?:ответ|попыт)|no submission|nothing has been submitted',val,re.I): item['status']='open'
            elif re.search(r'черновик|draft',val,re.I): item['status']='open'
            elif re.search(r'отправлен|представлен|сдан|submitted',val,re.I): item['status']='submitted'
        if 'статус оценивания' in key or 'grading status' in key:
            if re.fullmatch(r'оценено|оценен[ао]?|graded',val,re.I): item['status']='graded'
        if key in ('оценка','grade','балл','баллы'): item['grade']=val
        if 'отзыв' in key or 'feedback' in key: item['feedback']=val
        if 'срок сдачи' in key or 'due date' in key:
            t=cells[1].select_one('time[datetime]')
            if t:
                try: item['due']=int(datetime.fromisoformat(t['datetime'].replace('Z','+00:00')).timestamp())
                except ValueError: pass
    if item['kind']=='quiz':
        if re.search(r'(?:ваша итоговая оценка|your final grade|ваша оценка за этот тест)\s*[:—-]?\s*\d',text,re.I): item['status']='graded'
        elif re.search(r'попыток не было|нет попыток|no attempts',text,re.I): item['status']='open'
    # Direct downloads stay on Moodle, never proxy them through the planner.
    item['files']=[{'name':clean(a.get_text(' ',strip=True)) or 'Файл','url':safe_url(a['href'])} for a in doc.select('#region-main a[href*="pluginfile.php"]') if safe_url(a['href'])][:50]
    return item


def launch(p, headless):
    for channel in ('msedge','chrome',None):
        try: return p.chromium.launch(headless=headless, **({'channel':channel} if channel else {}))
        except Exception: pass
    raise SdoError('Не найден Edge/Chrome. Установи браузер или выполни установку Chromium из инструкции.')

def identity(ctx, userid, email):
    # Check own profile, then own editable profile form (GET only).
    for path in (f'/user/profile.php?id={userid}',f'/user/edit.php?id={userid}'):
        r=ctx.request.get(BASE+path,timeout=20000)
        if not r.ok or not safe_url(r.url): continue
        doc=soup(r.text()); found=set()
        for a in doc.select('a[href^="mailto:"]'): found.add(a['href'][7:].split('?')[0].lower())
        for inp in doc.select('input[name=email], #id_email'): found.add(str(inp.get('value','')).lower())
        if email.lower() in found: return True
    return False

def read_session(email, state=None):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=launch(p, state is not None)
        try:
            ctx=browser.new_context(storage_state=state, locale='ru-RU', timezone_id='Europe/Moscow') if state else browser.new_context(locale='ru-RU',timezone_id='Europe/Moscow')
            page=ctx.new_page(); page.goto(BASE+'/my/',wait_until='domcontentloaded',timeout=45000)
            deadline=time.monotonic()+(15 if state else 300)
            config=None
            while time.monotonic()<deadline:
                if page.is_closed(): raise SdoError('Окно входа было закрыто.')
                if safe_url(page.url):
                    try: config=page.evaluate('''() => ({uid:Number(window.M?.cfg?.userid||0),key:window.M?.cfg?.sesskey||'',login:!!document.querySelector('body#page-login-index, body.notloggedin')})''')
                    except Exception: config=None
                    if config and config['uid']>1 and config['key'] and not config['login']: break
                page.wait_for_timeout(800)
            else: raise SdoError('Сессия СДО истекла. Подключи СДО заново.' if state else 'Вход не завершён за 5 минут. Попробуй снова.')
            if not identity(ctx,config['uid'],email): raise SdoError('Не удалось подтвердить, что почта в профиле СДО совпадает с аккаунтом Пары. Проверь аккаунт в СДО.')
            return collect(ctx,config),ctx.storage_state()
        finally: browser.close()

def collect(ctx,cfg):
    errors=[]
    def get(path):
        r=ctx.request.get(safe_url(path),timeout=20000)
        if not r.ok or not safe_url(r.url) or '/login/' in urlsplit(r.url).path: raise SdoError('Страница СДО недоступна или требует повторного входа.')
        return r.text()
    def ajax(method,args):
        r=ctx.request.post(BASE+'/lib/ajax/service.php',params={'sesskey':cfg['key'],'info':method},data=[{'index':0,'methodname':method,'args':args}],timeout=20000)
        if not r.ok: raise SdoError('Moodle AJAX недоступен.')
        result=r.json()[0]
        if result.get('error'): raise SdoError('Moodle не предоставил данные.')
        return result['data']
    courses={}
    try:
        for offset in range(0,200,50):
            data=ajax('core_course_get_enrolled_courses_by_timeline_classification',{'classification':'inprogress','limit':50,'offset':offset,'sort':'fullname asc'})
            rows=data.get('courses',[])
            for c in rows:
                cid=str(c['id']); courses[cid]={'id':cid,'name':clean(soup(c.get('fullname') or c.get('shortname') or cid).get_text(' ',strip=True)),'url':BASE+'/course/view.php?id='+cid}
            if len(rows)<50: break
    except Exception:
        errors.append('Список текущих курсов через AJAX недоступен; использован список ссылок.')
        try: fallback=get('/my/courses.php')
        except Exception: fallback=get('/my/')
        for a in soup(fallback).select('a[href*="/course/view.php?id="]'):
            url=safe_url(a['href']); cid=parse_qs(urlsplit(url).query).get('id',[''])[0]
            if cid.isdigit(): courses[cid]={'id':cid,'name':clean(a.get_text(' ',strip=True)),'url':url}
    if not courses: errors.append('СДО не вернула ни одного курса. Проверь список курсов на портале.')
    events={}
    try:
        data=ajax('core_calendar_get_action_events_by_timesort',{'timesortfrom':int(time.time())-86400*90,'limitnum':100})
        for e in data.get('events',[]):
            u=safe_url(e.get('url') or e.get('action',{}).get('url') or '')
            mid=parse_qs(urlsplit(u).query).get('id',[''])[0]
            if mid and e.get('timesort') and re.fullmatch(r'/mod/(assign|quiz)/view\.php',urlsplit(u).path): events[mid]=int(e['timesort'])
    except Exception: errors.append('Календарь дедлайнов недоступен; часть сроков может отсутствовать.')
    budget=100
    for c in list(courses.values())[:60]:
        c.update(items=[],grades=[],tk=None,tk_label=None)
        try:
            html=get(c['url']); c['items']=course_modules(html)
            _,tk,label=grade_rows(html); c['tk'],c['tk_label']=tk,label
        except Exception: errors.append('Не удалось прочитать курс: '+c['name']); continue
        try:
            rows,tk,label=grade_rows(get('/grade/report/user/index.php?id='+c['id']))
            c['grades']=rows
            if tk is not None: c['tk'],c['tk_label']=tk,label
        except Exception: errors.append('Не удалось прочитать журнал: '+c['name'])
        for item in c['items']:
            if item['kind'] not in ('assign','quiz'): continue
            item['due']=events.get(item['id'])
            if budget<=0: continue
            budget-=1
            try: detail(get(item['url']),item)
            except Exception: item['status_label']='Не удалось прочитать статус'
        # Link grades only when exact title matches uniquely.
        for item in c['items']:
            matches=[r for r in c['grades'] if r['name'].casefold()==item['name'].casefold()]
            if len(matches)==1:
                r=matches[0]; item['grade']=item['grade'] or r['grade']; item['feedback']=item['feedback'] or r['feedback']
                if re.fullmatch(r'\d+(?:[.,]\d+)?(?:\s*%)?',item['grade']): item['status']='graded'
    if budget<=0: errors.append('За один цикл проверено до 100 заданий; остальные показаны без подтверждённого статуса.')
    return {'courses':list(courses.values())[:60],'updated':datetime.now(timezone.utc).isoformat(),'warnings':errors}
