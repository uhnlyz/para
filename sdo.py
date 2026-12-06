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
    for table in doc.select('table.user-grade, table.generaltable, table#user-grade, table.gradereport-user, table#user-grades'):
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
            pct=col('.column-percentage, .percentage', {'процент','проценты','percentage','%','процент выполнения'} )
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
                if val is None and len(text)<65:
                    nxt=el.find_next_sibling()
                    if nxt: val=percent(clean(nxt.get_text(' ',strip=True)))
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
        try: r=ctx.request.get(BASE+path,timeout=12000)
        except Exception: continue
        if not r.ok or not safe_url(r.url): continue
        doc=soup(r.text()); found=set()
        for a in doc.select('#region-main a[href^="mailto:"], .profile_tree a[href^="mailto:"]'): found.add(a['href'][7:].split('?')[0].lower())
        for inp in doc.select('input[name=email], #id_email, input[name=username][readonly], input[name=username][disabled]'): found.add(str(inp.get('value','')).lower())
        # Own profile may render the email as plain text, not a mailto link.
        for el in doc.select('.email, .emailaddress, [data-field=email]'):
            found.update(x.lower() for x in re.findall(r'[A-Za-z0-9._+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', el.get_text(' ',strip=True)))
        for dt in doc.select('#region-main dt, .profile_tree dt'):
            if re.fullmatch(r'адрес электронной почты|электронная почта|email address|email|e-mail',clean(dt.get_text(' ',strip=True)),re.I):
                dd=dt.find_next_sibling('dd')
                if dd: found.add(clean(dd.get_text(' ',strip=True)).lower())
        if email.lower() in found: return True
    return False

# Detect login in any tab of our own isolated browser, including an SSO popup.
# Only inspect the official Moodle origin; never read passwords or OTPs.
AUTH_CONFIG_JS = r"""() => {
    const cfg = window.M?.cfg || {};
    const menus = '.usermenu, #user-menu, #usermenu, [data-region="usermenu"], .user-menu, .usernavigation';
    const roots = [...document.querySelectorAll(menus)];
    const ownLinks = roots.flatMap(el => [...el.querySelectorAll('a[href]')]);
    const url = a => { try { return new URL(a.href, location.origin); } catch { return null; } };
    const logout = [...document.querySelectorAll('a[href]')].map(url).find(u => u && u.origin === location.origin && u.pathname === '/login/logout.php');
    const profiles = ownLinks.map(url).filter(u => u && u.origin === location.origin && ['/user/profile.php','/user/view.php','/user/edit.php'].includes(u.pathname));
    const valid = value => Number.isSafeInteger(Number(value)) && Number(value) > 1;
    const ids = [cfg.userid, ...profiles.map(u => u.searchParams.get('id')),
        ...roots.map(el => el.getAttribute('data-userid'))];
    const uid = ids.find(valid);
    const key = cfg.sesskey || logout?.searchParams.get('sesskey') || '';
    const login = !!document.querySelector('body#page-login-index, body.notloggedin') ||
        (/^\/login(?:\/|$)/.test(location.pathname) && !logout);
    return {uid: Number(uid || 0), key: String(key), login, logout: !!logout};
}"""

def read_session(email, state=None, progress=lambda x: None):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        progress('Открываю браузер СДО…')
        browser=launch(p, state is not None)
        try:
            ctx=browser.new_context(storage_state=state, locale='ru-RU', timezone_id='Europe/Moscow') if state else browser.new_context(locale='ru-RU',timezone_id='Europe/Moscow')
            page=ctx.new_page(); page.goto(BASE+'/my/',wait_until='domcontentloaded',timeout=45000)
            progress('Ожидаю завершения входа в официальном окне СДО…')
            deadline=time.monotonic()+(15 if state else 300)
            config=None; last_status='СДО: ожидание возврата с сайта входа.'
            last_report=0
            while time.monotonic()<deadline:
                pages=[tab for tab in ctx.pages if not tab.is_closed()]
                if not pages: raise SdoError('Окно входа было закрыто.')
                found=False
                for tab in reversed(pages):
                    if not safe_url(tab.url): continue
                    try: candidate=tab.evaluate(AUTH_CONFIG_JS)
                    except Exception: continue
                    if not safe_url(tab.url): continue
                    if candidate['uid']>1 and candidate['key'] and not candidate['login']:
                        # Keep original strict account verification below.
                        config=candidate; page=tab; found=True; break
                    if candidate['login']:
                        last_status='СДО: ещё открыта страница входа. Заверши вход в этом окне.'
                    else:
                        last_status=('СДО: страница открыта. ID аккаунта: '+('найден' if candidate['uid']>1 else 'не найден')+
                            '; ключ сессии: '+('найден' if candidate['key'] else 'не найден')+
                            '; ссылка выхода: '+('найдена' if candidate['logout'] else 'не найдена')+'. Открой «Личный кабинет» или «Мои курсы» в этом окне.')
                if found: break
                if time.monotonic()-last_report>=2:
                    progress(last_status); last_report=time.monotonic()
                try: pages[-1].wait_for_timeout(800)
                except Exception: time.sleep(.2)
            else:
                prefix='Сессия СДО истекла или не распознана. ' if state else 'Не удалось распознать вход за 5 минут. '
                raise SdoError(prefix+last_status)
            progress('Вход выполнен. Проверяю принадлежность аккаунта…')
            if not identity(ctx,config['uid'],email): raise SdoError('Вход выполнен, но СДО не позволила подтвердить совпадение почты в профиле. Открой профиль СДО и проверь университетский адрес. Данные не импортированы.')
            progress('Аккаунт подтверждён. Получаю список курсов…')
            return collect(ctx,config,page,progress),ctx.storage_state()
        finally: browser.close()

def collect(ctx,cfg,page=None,progress=lambda x: None):
    errors=[]
    def get(path):
        r=ctx.request.get(safe_url(path),timeout=20000)
        if not r.ok or not safe_url(r.url) or '/login/' in urlsplit(r.url).path: raise SdoError('Страница СДО недоступна или требует повторного входа.')
        html=r.text()
        if soup(html).select_one('body#page-login-index, body.notloggedin'): raise SdoError('СДО требует повторного входа.')
        return html
    def ajax(method,args):
        r=ctx.request.post(BASE+'/lib/ajax/service.php',params={'sesskey':cfg['key'],'info':method},data=[{'index':0,'methodname':method,'args':args}],timeout=20000)
        if not r.ok: raise SdoError('Moodle AJAX недоступен.')
        result=r.json()[0]
        if result.get('error'): raise SdoError('Moodle не предоставил данные.')
        return result['data']
    courses={}
    def add_course(cid,name):
        cid=str(cid); name=clean(soup(str(name or '')).get_text(' ',strip=True))
        if cid.isdigit() and int(cid)>1 and name:
            courses.setdefault(cid,{'id':cid,'name':name,'url':BASE+'/course/view.php?id='+cid})
    def links(html,overview=False):
        for a in soup(html).select('a[href]'):
            u=urlsplit(safe_url(a['href'])); q=parse_qs(u.query)
            if u.path=='/course/view.php': cid=q.get('id',[''])[0]
            elif overview and u.path=='/grade/report/user/index.php': cid=q.get('id',[''])[0]
            else: continue
            name=clean(a.get_text(' ',strip=True))
            if name: add_course(cid,name)
    # Prioritize current courses; 'all' also finds courses Moodle labels past/future.
    ajax_ok=False
    for classification in ('inprogress','all','future','past'):
        try:
            for offset in range(0,200,50):
                data=ajax('core_course_get_enrolled_courses_by_timeline_classification',{'classification':classification,'limit':50,'offset':offset,'sort':'fullname asc'})
                rows=data.get('courses',[]) if isinstance(data,dict) else data
                for c in rows: add_course(c['id'],c.get('fullname') or c.get('shortname'))
                if len(rows)<50: break
            ajax_ok=True
            if classification=='all' and courses: break
        except Exception: continue
    if not courses:
        # Moodle's overview report is server-rendered, unlike the JS dashboard.
        for path in ('/grade/report/overview/index.php','/my/courses.php','/my/'):
            try: links(get(path),overview=path.startswith('/grade/'))
            except Exception: continue
            if courses: break
    if not courses and page is not None:
        for path in ('/my/courses.php','/my/'):
            try:
                page.goto(BASE+path,wait_until='domcontentloaded',timeout=20000)
                page.wait_for_selector('#region-main a[href*="/course/view.php?id="]',timeout=10000)
                links(page.content())
                if courses: break
            except Exception: continue
    if not courses: raise SdoError('Вход подтверждён, но список курсов пуст. Проверены AJAX, журнал оценок и личный кабинет. Проверь, видны ли курсы в самом СДО.')
    if not ajax_ok: errors.append('Список курсов загружен из HTML, AJAX недоступен.')
    progress(f'Найдено курсов: {len(courses)}. Загружаю журналы оценок…')
    events={}
    try:
        data=ajax('core_calendar_get_action_events_by_timesort',{'timesortfrom':int(time.time())-86400*90,'limitnum':100})
        for e in data.get('events',[]):
            u=safe_url(e.get('url') or e.get('action',{}).get('url') or '')
            mid=parse_qs(urlsplit(u).query).get('id',[''])[0]
            if mid and e.get('timesort') and re.fullmatch(r'/mod/(assign|quiz)/view\.php',urlsplit(u).path): events[mid]=int(e['timesort'])
    except Exception: errors.append('Календарь дедлайнов недоступен; часть сроков может отсутствовать.')
    budget=100
    selected=list(courses.values())[:60]
    if len(courses)>60: errors.append('Показаны первые 60 курсов.')
    for i,c in enumerate(selected,1):
        progress(f'Журнал и материалы: {i} из {len(selected)} курсов…')
        c.update(items=[],grades=[],tk=None,tk_label=None)
        try:
            html=get(c['url']); c['items']=course_modules(html)
            _,tk,label=grade_rows(html); c['tk'],c['tk_label']=tk,label
        except Exception: errors.append('Не удалось прочитать курс: '+c['name'])
        try:
            rows,tk,label=grade_rows(get('/grade/report/user/index.php?id='+c['id']))
            c['grades']=rows
            if tk is not None: c['tk'],c['tk_label']=tk,label
        except Exception: errors.append('Не удалось прочитать журнал: '+c['name'])
    detail_deadline=time.monotonic()+60
    for i,c in enumerate(selected,1):
        progress(f'Проверяю статусы заданий: {i} из {len(selected)} курсов…')
        for item in c['items']:
            if item['kind'] not in ('assign','quiz'): continue
            item['due']=events.get(item['id'])
            if budget<=0 or time.monotonic()>detail_deadline: continue
            budget-=1
            try: detail(get(item['url']),item)
            except Exception: item['status_label']='Не удалось прочитать статус'
        # Link grades only when exact title matches uniquely.
        for item in c['items']:
            matches=[r for r in c['grades'] if r['name'].casefold()==item['name'].casefold()]
            if len(matches)==1:
                r=matches[0]; item['grade']=item['grade'] or r['grade']; item['feedback']=item['feedback'] or r['feedback']
                if re.fullmatch(r'\d+(?:[.,]\d+)?(?:\s*%)?',item['grade']): item['status']='graded'
    if budget<=0 or time.monotonic()>detail_deadline: errors.append('Часть статусов заданий не проверена за этот цикл; журнал оценок загружается отдельно.')
    return {'courses':list(courses.values())[:60],'updated':datetime.now(timezone.utc).isoformat(),'warnings':errors}
