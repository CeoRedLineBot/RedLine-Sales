#!/usr/bin/env python3
"""RedLinePanel sales admin companion. No core modification."""
import argparse, getpass, http.cookiejar, json, os, re, secrets, sys, time
from pathlib import Path
from urllib import request, parse, error
from bs4 import BeautifulSoup

STATE = Path(os.environ.get('REDLINE_SALES_STATE', '/var/lib/redline-sales-admin'))
MENU = [['📊 وضعیت فروش','💰 تعرفه پنل دلخواه'],['📦 پکیج‌ها','➕ پکیج جدید'],['✏️ ویرایش پکیج','👥 نماینده‌ها'],['🧾 سفارش‌ها','لغو']]
TARIFFS = {'pricegb':'قیمت هر گیگ (تومان)', 'mingb':'حداقل گیگ', 'priceuser':'قیمت هر کاربر (تومان)', 'minusers':'حداقل تعداد کاربر', 'custdevices':'سقف دستگاه هر کاربر (۰ نامحدود)', 'custdays':'سقف روز هر کاربر (۰ نامحدود)', 'customon':'فعال بودن پنل دلخواه (۱ یا ۰)'}
PKG = [('name','نام پکیج (حداکثر ۶۰ حرف)'),('credit','اعتبار گیگ (۰ = ترافیک نامحدود)'),('price','قیمت به تومان'),('maxclients','سقف کاربر (۰ = بدون سقف)'),('maxdevices','سقف دستگاه (۰ = بدون سقف)'),('maxdays','سقف روز هر کاربر (۰ = بدون سقف)'),('billing','نوع حساب: usage (مصرف) یا sale (فروش)'),('kind','نوع اتصال: direct / mixed / tunnel'),('category','دسته‌بندی ربات؛ برای پیش‌فرض - بفرست'),('inbounds','شناسه کانفیگ‌ها با فاصله؛ یا all'),('templates','شناسه پلن‌های مجاز با فاصله؛ یا all'),('nocap','اجازه کاربر با حجم نامحدود: ۱/۰'),('disabled','غیرفعال بودن پکیج: ۱/۰')]
class Failure(Exception): pass

def atomic(path, content):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    tmp=path.with_name(path.name+'.'+secrets.token_hex(4))
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f: f.write(content)
        os.replace(tmp,path)
    finally:
        if tmp.exists(): tmp.unlink()

def origin(url):
    p=parse.urlsplit(url)
    return (p.scheme,p.hostname,p.port or 443)
class SameOrigin(request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if origin(req.full_url)!=origin(newurl): raise Failure('تغییر مسیر به دامنه دیگر مسدود شد.')
        if req.get_method()=='POST' and code in (307,308): raise Failure('ارسال مجدد خودکار درخواست مسدود شد.')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def baseurl(value):
    value=value.strip().rstrip('/')
    p=parse.urlsplit(value)
    if p.scheme!='https' or not p.hostname or p.username or p.password or p.query or p.fragment or p.path: raise Failure('آدرس HTTPS ریشه پنل را وارد کنید؛ بدون مسیر اضافی.')
    _=p.port
    return value

def soup(html): return BeautifulSoup(html,'html.parser')
def form_values(form):
    if not form: raise Failure('فرم مورد انتظار پیدا نشد.')
    values={}
    for tag in form.find_all(['input','select','textarea']):
        name=tag.get('name'); typ=tag.get('type','text')
        if not name or tag.has_attr('disabled') or typ in ('submit','button','reset','file','image'): continue
        if tag.name=='input':
            if typ in ('checkbox','radio') and not tag.has_attr('checked'): continue
            val=[tag.get('value','on' if typ in ('checkbox','radio') else '')]
        elif tag.name=='textarea': val=[tag.get_text()]
        else:
            opts=tag.find_all('option'); selected=[o for o in opts if o.has_attr('selected') and not o.has_attr('disabled')]
            if not selected and not tag.has_attr('multiple'): selected=[o for o in opts if not o.has_attr('disabled')][:1]
            val=[o.get('value',o.get_text()) for o in selected]
        if val: values.setdefault(name,[]).extend(val)
    return values

def one(d,k,default=''): return d.get(k,[default])[0]
def signature(d): return {k:v for k,v in d.items() if k!='csrf'}
def replace(d,changes):
    out={k:list(v) for k,v in d.items()}
    for k,v in changes.items():
        if v is None or v==[]: out.pop(k,None)
        else: out[k]=v if isinstance(v,list) else [str(v)]
    return out

def form_post_data(d): return parse.urlencode([(k,v) for k,vs in d.items() for v in vs]).encode()
def package_forms(page):
    result={}
    for dialog in page.select('dialog[id^="pkg-"]'):
        f=dialog.find('form',action='/salesbot/packages')
        if f:
            key=dialog['id'][4:]; d=form_values(f)
            if key=='new' and 'id' not in d or key.isdigit() and one(d,'id')==key: result[key]=f
    if 'new' not in result: raise Failure('فرم پکیج جدید پیدا نشد؛ نسخه پنل را بررسی کنید.')
    return result

def require_csrf(d):
    if not one(d,'csrf'): raise Failure('توکن CSRF پیدا نشد؛ هیچ تغییری انجام نشد.')

def numeric(s,lo=0,hi=10**12):
    s=s.strip().translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩','01234567890123456789')).replace(',','').replace('٬','')
    if not re.fullmatch(r'[0-9]{1,14}',s) or not lo<=int(s)<=hi: raise Failure(f'عدد صحیح بین {lo} و {hi} وارد کن.')
    return str(int(s))

def option_ids(form,name): return [i['value'] for i in form.select(f'input[name="{name}"][value]')]
def allowed_ids(value,options,all_empty=False):
    if value.lower()=='all': return [] if all_empty else options
    ids=list(dict.fromkeys(value.replace(',',' ').split()))
    if not ids or any(i not in options for i in ids): raise Failure('شناسه نامعتبر است؛ فقط از فهرست مجاز انتخاب کن.')
    return ids

def normalize(key,value,form=None):
    value=value.strip()
    if key in ('customon','nocap','disabled'):
        return ['on'] if numeric(value,0,1)=='1' else None
    if key=='name':
        if not value or len(value)>60 or '\n' in value: raise Failure('نام باید ۱ تا ۶۰ حرف باشد.')
        return value
    if key=='category':
        if len(value)>80: raise Failure('دسته‌بندی حداکثر ۸۰ حرف.')
        return '' if value=='-' else value
    if key=='billing':
        if value not in ('usage','sale'): raise Failure('usage یا sale وارد کن.')
        return value
    if key=='kind':
        if value not in ('direct','mixed','tunnel'): raise Failure('direct / mixed / tunnel وارد کن.')
        return value
    if key in ('inbounds','templates'):
        opts=option_ids(form,key)
        if key=='inbounds' and not opts: raise Failure('هیچ کانفیگی از پنل دریافت نشد؛ ذخیره متوقف شد.')
        return allowed_ids(value,opts,key=='templates')
    return numeric(value, 1 if key in ('price','minusers') else 0,10**12 if key in ('price','pricegb','priceuser') else 1000000)

class Panel:
    def __init__(self,base,jar):
        self.base=baseurl(base); self.jar=http.cookiejar.MozillaCookieJar(str(jar)); self.path=jar
        if jar.exists(): self.jar.load(ignore_discard=True,ignore_expires=False)
        self.opener=request.build_opener(SameOrigin(),request.HTTPCookieProcessor(self.jar))
    def load(self,path,values=None):
        if not path.startswith('/') or path.startswith('//'): raise Failure('مسیر نامعتبر.')
        # Match the browser-style headers confirmed by the live login diagnostic.
        req=request.Request(self.base+path,data=None if values is None else form_post_data(values),headers={'User-Agent':'Mozilla/5.0 Chrome/131.0.0.0 Safari/537.36','Origin':self.base,'Referer':self.base+'/login','Accept':'text/html'})
        try:
            with self.opener.open(req,timeout=25) as r:
                final=parse.urlsplit(r.geturl()).path
                data=r.read(3_000_001)
                if len(data)>3_000_000: raise Failure('پاسخ بیش از حد بزرگ است.')
                return soup(data),final
        except (error.URLError,TimeoutError): raise Failure('ارتباط با پنل ناموفق یا نامشخص است؛ قبل از تکرار، وضعیت را بررسی کن.') from None
    def sales(self):
        page,path=self.load('/salesbot')
        if path!='/salesbot' or not page.select_one('form[action="/salesbot"]'): raise Failure('نشست مدیر معتبر نیست؛ دستور authorize را در SSH اجرا کن.')
        return page
    def reseller_form(self):
        page,path=self.load('/resellers/new')
        f=next((x for x in page.find_all('form') if x.find('input',attrs={'name':'username'}) and x.find('input',attrs={'name':'credit'}) and x.find('select',attrs={'name':'billing'})),None)
        if path.startswith('/login') or page.select_one('form[action="/login"]'): raise Failure('نشست مدیر معتبر نیست؛ دوباره authorize را اجرا کنید.')
        if path!='/resellers/new' or f is None: raise Failure('فرم ساخت نماینده یافت نشد؛ حساب مدیر کل و نسخه پنل را بررسی کنید. مسیر پاسخ: '+path[:120])
        d=form_values(f); require_csrf(d); return f,d
    def authorize(self,username,password,otp,verify=None):
        self.jar.clear()
        page,path=self.load('/login')
        f=page.select_one('form[action="/login"]')
        if not f: raise Failure('فرم ورود پنل یافت نشد؛ آدرس HTTPS ریشه پنل را بررسی کنید.')
        page,path=self.load('/login',replace(form_values(f),{'username':username,'password':password}))
        if path=='/login/2fa' or page.select_one('form[action="/login/2fa"]'):
            if not page.select_one('form[action="/login/2fa"]'): page,_=self.load('/login/2fa')
            d=form_values(page.select_one('form[action="/login/2fa"]')); require_csrf(d)
            code=otp().strip()
            if not re.fullmatch(r'\d{6}',code): raise Failure('ورود دومرحله‌ای فعال است؛ کد شش رقمی معتبر وارد کنید .')
            page,path=self.load('/login/2fa',replace(d,{'code':code}))
            if path=='/login/2fa' or page.select_one('form[action="/login/2fa"]'): raise Failure('کد ورود دومرحله‌ای پذیرفته نشد یا منقضی شده است.')
        if path=='/login' or page.select_one('form[action="/login"]'):
            if 'تلاش زیاد' in page.get_text(' ',strip=True): raise Failure('تلاش زیاد؛ ۱۵ دقیقه صبر کنید و دوباره وارد شوید.')
            raise Failure('ورود به پنل پذیرفته نشد؛ نام کاربری و رمز مدیر کل را بررسی کنید.')
        (verify or self.sales)()
        self.path.parent.mkdir(parents=True,exist_ok=True)
        # Save verified session atomically; preserve previous session on failed login.
        tmp=self.path.with_name(self.path.name+'.'+secrets.token_hex(8))
        try:
            fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600); os.close(fd)
            self.jar.save(str(tmp),ignore_discard=True,ignore_expires=False); os.replace(tmp,self.path)
        finally:
            if tmp.exists(): tmp.unlink()
    def snapshot(self,kind,key='new'):
        page=self.sales(); f=page.select_one('form[action="/salesbot"]') if kind=='tariff' else package_forms(page).get(key)
        d=form_values(f); require_csrf(d)
        return d,f
    def apply(self,kind,key,before,changes):
        current,_=self.snapshot(kind,key)
        if signature(current)!=signature(before): raise Failure('تنظیمات در فاصله تأیید تغییر کرده‌اند؛ دوباره شروع کن.')
        desired=replace(current,changes)
        if kind=='tariff':
            if one(current,'token'): raise Failure('فرم توکن را آشکار کرده؛ ذخیره خودکار متوقف شد.')
            self.load('/salesbot',desired)
            after,_=self.snapshot(kind,key)
            expected={k:desired.get(k) for k in set(current)|set(desired) if k not in ('csrf','token')}
            if not matches(after,expected): raise Failure('ذخیره یا حفظ سایر تنظیمات از روی فرم تأیید نشد؛ قبل از تکرار بررسی کن.')
            return 'تعرفه در فرم واقعی پنل ذخیره و بازخوانی شد.'
        page=self.sales(); forms=package_forms(page)
        if key=='new' and any(one(form_values(f),'name')==one(desired,'name') for k,f in forms.items() if k!='new'): raise Failure('پکیج با این نام موجود است؛ نام دیگری انتخاب کن.')
        self.load('/salesbot/packages',desired)
        fs=package_forms(self.sales())
        candidates=[form_values(f) for k,f in fs.items() if k!='new' and (key=='new' or k==key)]
        expected={k:v for k,v in desired.items() if k not in ('csrf','id')}
        # Server may normalize optional category; verify intended fields (incl absent checkboxes).
        expected.update(changes)
        if not any(matches(d,expected) for d in candidates): raise Failure('ذخیره پکیج از روی فرم تأیید نشد؛ قبل از تکرار لیست پکیج‌ها را بررسی کن.')
        return 'پکیج در پنل ذخیره و بازخوانی شد.'
    def stats(self): return '\n'.join(x.get_text(' ',strip=True) for x in self.sales().select('.stat')) or 'آمار پیدا نشد.'
    def packages(self):
        fs=package_forms(self.sales()); lines=[]
        for k,f in fs.items():
            if k=='new': continue
            d=form_values(f); lines.append(f'{k} | {one(d,"name")} | {one(d,"credit")} GB | {one(d,"price")} تومان | '+('خاموش' if 'disabled' in d else 'فعال'))
        return '\n'.join(lines) or 'پکیجی وجود ندارد.'
    def table(self,path):
        p,final=self.load(path)
        if final!=path: raise Failure('دسترسی معتبر نیست.')
        table=p.select_one('table')
        if not table: raise Failure('جدول مورد انتظار پیدا نشد.')
        return '\n'.join(' | '.join(td.get_text(' ',strip=True) for td in tr.find_all('td',recursive=False)[:-1]) for tr in table.select('tbody tr')[:20]) or 'ردیفی نیست.'

def matches(actual,expected):
    for k,v in expected.items():
        want=[] if v is None else v if isinstance(v,list) else [str(v)]
        got=actual.get(k,[])
        if k in ('inbounds','templates'): 
            if set(got)!=set(want): return False
        elif got!=want: return False
    return True

class Telegram:
    def __init__(self,token):
        if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+',token): raise Failure('توکن ربات نامعتبر است.')
        self.base='https://api.telegram.org/bot'+token+'/'
        self.opener=request.build_opener(SameOrigin())
    def call(self,method,**payload):
        try:
            return self._call(method, **payload)
        except Failure as exc:
            message = str(exc).lower()
            markup = payload.get('reply_markup', {})
            keyboard = markup.get('inline_keyboard') if isinstance(markup, dict) else None
            if not keyboard or not message.startswith('telegram http 400:') or not any(
                hint in message for hint in ('button', 'reply markup', 'reply_markup', 'custom emoji', 'style')
            ):
                raise
            plain = [[{key: value for key, value in button.items()
                       if key not in ('style', 'icon_custom_emoji_id')} for button in row] for row in keyboard]
            if plain == keyboard:
                raise
            return self._call(method, **{**payload, 'reply_markup': {**markup, 'inline_keyboard': plain}})

    def _call(self,method,**payload):
        req=request.Request(self.base+method,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
        started=time.monotonic()
        try:
            with self.opener.open(req,timeout=4 if method=='answerCallbackQuery' else 40) as r: d=json.load(r)
            if not d.get('ok'): raise Failure('درخواست تلگرام موفق نبود.')
            return d['result']
        except error.HTTPError as e:
            try:
                detail=json.loads(e.read(8192)).get('description','')
            except Exception: detail=''
            detail=re.sub(r'[0-9]+:[A-Za-z0-9_-]+','[hidden]',str(detail))
            detail=re.sub(r'https?://\S+','[hidden]',detail).replace('\n',' ')[:300]
            raise Failure(f'Telegram HTTP {e.code}: {detail or "API request rejected"}') from None
        except (error.URLError,TimeoutError,ValueError): raise Failure('ارتباط تلگرام ناموفق است؛ شبکه یا DNS سرور را بررسی کنید.') from None
        finally:
            elapsed=time.monotonic()-started
            if method!='getUpdates' and elapsed>=2:
                print(f'Telegram slow API: {method} {elapsed:.1f}s',flush=True)
    def receipt_image(self,file_id):
        info=self.call('getFile',file_id=file_id)
        path=info.get('file_path','')
        if not re.fullmatch(r'[A-Za-z0-9_/-]+\.[A-Za-z0-9]{1,6}',path) or path.startswith('/') or info.get('file_size',0)>10_000_000: raise Failure('مسیر یا اندازه رسید نامعتبر است.')
        url=self.base.replace('https://api.telegram.org/bot','https://api.telegram.org/file/bot',1)+path
        try:
            with self.opener.open(url,timeout=25) as r: data=r.read(10_000_001)
        except (error.URLError,TimeoutError): raise Failure('دریافت تصویر رسید از تلگرام ناموفق است.') from None
        if len(data)>10_000_000: raise Failure('اندازه رسید بیش از حد مجاز است.')
        if data.startswith(b'\xff\xd8\xff'): return data,'image/jpeg'
        if data.startswith(b'\x89PNG\r\n\x1a\n'): return data,'image/png'
        raise Failure('فرمت تصویر رسید پشتیبانی نمی‌شود.')
    def send(self,chat,text,keyboard=None):
        for i in range(0,len(text),3500):
            opts={'chat_id':chat,'text':text[i:i+3500]}
            if keyboard: opts['reply_markup']={'keyboard':keyboard,'resize_keyboard':True}
            self.call('sendMessage',**opts)

class Controller:
    def __init__(self,telegram,panel_factory,admins): self.t=telegram; self.panel=panel_factory; self.admins=set(admins); self.states={}
    def send(self,chat,text,k=None): self.t.send(chat,text,k)
    def prompt(self,chat,state):
        key,label=state['fields'][state['i']]; current=one(state['before'],key)
        if key in ('inbounds','templates'):
            choices=[]
            for i in state['form'].select(f'input[name="{key}"][value]'):
                choices.append(i['value']+' — '+i.parent.get_text(' ',strip=True))
            label+='\n'+'\n'.join(choices)
        if key in ('customon','nocap','disabled'): current='1' if key in state['before'] else '0'
        self.send(chat,label+'\n'+('فعلی: '+current+'\n' if current else '')+'برای حفظ مقدار فعلی: keep', [['keep','لغو']])
    def start(self,chat,kind,key='new'):
        d,f=self.panel().snapshot(kind,key)
        fields=list(TARIFFS.items()) if kind=='tariff' else PKG
        state={'kind':kind,'key':key,'before':d,'form':f,'fields':fields,'i':0,'changes':{},'expires':time.monotonic()+900}
        self.states[chat]=state; self.prompt(chat,state)
    def handle(self,update):
        msg=update.get('message',{}); sender=msg.get('from',{}).get('id'); c=msg.get('chat',{}); chat=c.get('id'); text=msg.get('text','').strip()
        if sender not in self.admins or c.get('type')!='private' or chat!=sender or not text: return
        if abs(time.time()-msg.get('date',0))>300: return
        try: self.dispatch(chat,text)
        except Failure as e: self.send(chat,str(e))
        except Exception: self.send(chat,'خطای غیرمنتظره؛ نتیجه را در پنل بررسی کن. اطلاعات محرمانه در لاگ ثبت نشد.')
    def dispatch(self,chat,text):
        if text in ('/start','/admin','لغو','/cancel'):
            self.states.pop(chat,None); self.send(chat,'🔴 RedLinePanel | مدیریت فروش نمایندگی',MENU); return
        st=self.states.get(chat)
        if st and time.monotonic()>st['expires']: self.states.pop(chat,None); st=None; self.send(chat,'زمان عملیات تمام شد؛ دوباره شروع کن.',MENU)
        if st:
            if st.get('mode')=='pick':
                key=numeric(text,1); self.start(chat,'package',key); return
            if 'confirm' in st:
                if text!=st['confirm']: self.send(chat,'فقط دکمه تأیید همین عملیات یا لغو را بزن.'); return
                self.states.pop(chat,None)
                self.send(chat,self.panel().apply(st['kind'],st['key'],st['before'],st['changes']),MENU); return
            key,label=st['fields'][st['i']]
            if text!='keep': st['changes'][key]=normalize(key,text,st['form'])
            st['i']+=1
            if st['i']<len(st['fields']): self.prompt(chat,st); return
            d=replace(st['before'],st['changes'])
            if st['kind']=='tariff' and 'customon' in d and (int(one(d,'pricegb','0') or 0)<=0 or int(one(d,'priceuser','0') or 0)<=0):
                self.states.pop(chat,None); raise Failure('برای فعال‌کردن پنل دلخواه هر دو تعرفه باید مثبت باشند. دوباره شروع کن.')
            if st['kind']=='package' and (not one(d,'name') or not one(d,'price') or int(one(d,'price'))<=0 or not d.get('inbounds') or (one(d,'credit')=='0' and int(one(d,'maxclients','0') or 0)<=0)):
                self.states.pop(chat,None); raise Failure('نام، قیمت مثبت، کانفیگ و برای پنل نامحدود سقف کاربر مثبت لازم است. دوباره شروع کن.')
            if not st['changes']: self.states.pop(chat,None); self.send(chat,'تغییری ثبت نشد.',MENU); return
            st['confirm']='تأیید '+str(secrets.randbelow(900000)+100000)
            def shown(key):
                vals=d.get(key,[])
                if key in ('customon','disabled','nocap'): return '۱' if vals else '۰'
                if key=='templates' and not vals: return 'همه'
                return ', '.join(vals) or '—'
            preview='\n'.join(label+': '+shown(key) for key,label in st['fields'])
            self.send(chat,'قبل از ذخیره بررسی کن:\n'+preview,[[st['confirm'],'لغو']]); return
        if text=='📊 وضعیت فروش': self.send(chat,self.panel().stats(),MENU)
        elif text=='📦 پکیج‌ها': self.send(chat,self.panel().packages(),MENU)
        elif text=='💰 تعرفه پنل دلخواه': self.start(chat,'tariff')
        elif text=='➕ پکیج جدید': self.start(chat,'package')
        elif text=='✏️ ویرایش پکیج':
            self.send(chat,self.panel().packages()+'\nشناسه پکیج را وارد کن.',[['لغو']]); self.states[chat]={'mode':'pick','expires':time.monotonic()+300}
        elif text=='👥 نماینده‌ها': self.send(chat,self.panel().table('/resellers'),MENU)
        elif text=='🧾 سفارش‌ها': self.send(chat,'۲۰ ردیف اول جدول سفارش‌های پنل (ممکن است شامل فروش کاربران هم باشد):\n'+self.panel().table('/orders'),MENU)
        else: self.send(chat,'از منو انتخاب کن.',MENU)

def config(): return json.loads((STATE/'config.json').read_text())
def panel(c): return Panel(c['panel_url'],STATE/'session.cookies')
def main():
    ap=argparse.ArgumentParser(); ap.add_argument('action',choices=['configure','authorize','check','run']); args=ap.parse_args()
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    if args.action=='configure':
        url=baseurl(input('RedLinePanel HTTPS URL: ')); token=getpass.getpass('NEW management bot token (not sales bot token): ')
        ids=[int(n) for n in re.split(r'[, ]+',input('Admin numeric Telegram IDs: ').strip()) if n]
        if not ids or any(i<=0 for i in ids): raise Failure('آیدی عددی مدیر لازم است.')
        tg=Telegram(token); info=tg.call('getMe'); wh=tg.call('getWebhookInfo')
        if wh.get('url'): raise Failure('این توکن webhook فعال دارد؛ یک ربات جدید بساز.')
        atomic(STATE/'config.json',json.dumps({'panel_url':url,'bot_token':token,'admins':ids})); print('Configured @'+info['username']); return
    c=config()
    if args.action=='authorize': panel(c).authorize(input('Panel admin username: '),getpass.getpass('Panel admin password: '),lambda:getpass.getpass('2FA code: ')); print('Authorization OK.'); return
    if args.action=='check': print(panel(c).stats()); return
    tg=Telegram(c['bot_token']); ctrl=Controller(tg,lambda:panel(c),c['admins']); offset_file=STATE/'offset'; offset=int(offset_file.read_text()) if offset_file.exists() else 0
    while True:
        try:
            updates=tg.call('getUpdates',offset=offset,timeout=25,allowed_updates=['message'])
            for u in updates:
                n=u['update_id']+1
                if n<=offset: continue
                atomic(offset_file,str(n)); offset=n # at-most-once; fail closed on crash
                ctrl.handle(u)
        except Exception:
            print('Telegram polling or local state error; retrying without secret details.',flush=True); time.sleep(5)
if __name__=='__main__':
    try: main()
    except (Failure,ValueError,OSError) as exc:
        print(str(exc) if isinstance(exc,Failure) else 'Configuration or local file error.',file=sys.stderr); sys.exit(1)
