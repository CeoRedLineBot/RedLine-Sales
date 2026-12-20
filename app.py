#!/usr/bin/env python3
import argparse, contextlib, fcntl, getpass, hashlib, hmac, html, json, os, re, secrets, sqlite3, sys, time, threading
from pathlib import Path
import web_access
import catalog, catalog_web, sales_plus, receipt_plus, plus_web, store_tools, tools_web
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from panel_adapter import Panel, Telegram, Failure, form_values, require_csrf, replace, one, option_ids, numeric, baseurl, atomic
ROOT=Path(os.environ.get('REDLINE_SALES_HOME','/var/lib/redline-sales'))
STATIC=Path(__file__).parent/'static'
TOPICS={'start':'👋 شروع ربات','receipt':'🧾 رسیدها','trial':'🎁 پنل تست','purchase':'🛒 سفارش‌ها','payment':'💳 پرداخت‌ها','error':'⚠️ خطاها','block':'🚫 بلاکی‌ها','admin':'⚙️ مدیریت','support':'💬 پشتیبانی','expiry':'⏰ انقضای تست'}
DEFAULT={'pricegb':0,'priceuser':0,'mingb':10,'minusers':5,'devices':2,'days':30,'inbounds':[],'trialgb':5,'trialusers':3,'trialhours':24,'trialmax':1,'trial_enabled':False,'auto_trials':False,'config_trial_enabled':False,'config_trialmax':1,'config_trialgb':1,'config_trialdays':1,'card':'','holder':'','support':'','welcome':'به فروشگاه نمایندگی خوش آمدید!','channel':'','group':0,'topics':{},'panel_url':'','live_provision':False}
MENU=[['🛒 خرید نمایندگی','🎨 پنل دلخواه'],['🎁 پنل تست','📋 سفارش‌های من'],['💬 پشتیبانی','📘 راهنما']]
ADMIN=[['📊 آمار','📦 تعرفه‌ها'],['➕ پکیج جدید','⚙️ تنظیم تعرفه'],['🔌 کانفیگ‌ها','🔗 اتصال پنل'],['🧾 سفارش‌های باز','🎁 تست‌ها'],['📣 گزارش‌ها','🚫 مسدودسازی'],['🏠 فروشگاه']]
class Store:
 def __init__(self,path):
  self.path=str(path); Path(path).parent.mkdir(parents=True,exist_ok=True)
  with self.db() as c: c.executescript('''
  CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, created INTEGER, blocked INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS packages(id INTEGER PRIMARY KEY, name TEXT UNIQUE, gb INTEGER, users INTEGER, price INTEGER, devices INTEGER, days INTEGER, inbounds TEXT, active INTEGER DEFAULT 1);
  CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, uid INTEGER, kind TEXT, spec TEXT, price INTEGER, status TEXT, created INTEGER, receipt TEXT DEFAULT '', account TEXT DEFAULT '', expires INTEGER DEFAULT 0, notified INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, category TEXT, body TEXT, created INTEGER, sent INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS updates(id INTEGER PRIMARY KEY);
  CREATE TABLE IF NOT EXISTS trial_resets(uid INTEGER PRIMARY KEY, through_id INTEGER NOT NULL);
  CREATE INDEX IF NOT EXISTS orders_customer_trials ON orders(uid,id) WHERE kind='trial' AND status!='rejected';
  ''')
  with self.db() as c: catalog.Catalog.schema(c); sales_plus.schema(c); store_tools.schema(c)
 @contextlib.contextmanager
 def db(self):
  c=sqlite3.connect(self.path,timeout=10); c.row_factory=sqlite3.Row
  try: yield c; c.commit()
  except: c.rollback(); raise
  finally: c.close()
 @contextlib.contextmanager
 def report_lock(self):
  with open(self.path+'.reports.lock','a') as lock:
   fcntl.flock(lock,fcntl.LOCK_EX)
   yield
 def get(self,k):
  with self.db() as c: r=c.execute('SELECT v FROM settings WHERE k=?',(k,)).fetchone()
  return json.loads(r[0]) if r else json.loads(json.dumps(DEFAULT.get(k)))
 def set(self,k,v):
  with self.db() as c: c.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',(k,json.dumps(v)))
 def event(self,cat,body):
  with self.db() as c:
   r=c.execute('SELECT v FROM settings WHERE k=?',('disabled_reports',)).fetchone(); disabled=json.loads(r[0]) if r else []
   c.execute('INSERT INTO events(category,body,created,sent) VALUES(?,?,?,?)',(cat,body[:1500],int(time.time()),2 if cat in disabled else 0))
 def rows(self,sql,args=()):
  with self.db() as c: return [dict(r) for r in c.execute(sql,args).fetchall()]
 def user(self,u):
  with self.db() as c: return c.execute('INSERT OR IGNORE INTO users(id,created) VALUES(?,?)',(u,int(time.time()))).rowcount==1
 def block(self,u,value):
  self.user(u)
  with self.db() as c: c.execute('UPDATE users SET blocked=? WHERE id=?',(int(value),u))
  self.event('block',f'کاربر {u} | مسدود: {value}')
 def isblocked(self,u): return bool(self.rows('SELECT id FROM users WHERE id=? AND blocked=1',(u,)))
 def add_package(self,name,gb,users,price,devices,days,ids):
  name=name.strip(); gb=integer(gb,0,1000000); users=integer(users,0,1000000); price=integer(price,1,10**12); devices=integer(devices,0,10000); days=integer(days,0,3650)
  if not name or len(name)>60 or not (gb or users): raise Failure('نام یا محدودیت پکیج نامعتبر است.')
  ids=ids_valid(ids)
  with self.db() as c: return c.execute('INSERT INTO packages(name,gb,users,price,devices,days,inbounds) VALUES(?,?,?,?,?,?,?)',(name,gb,users,price,devices,days,json.dumps(ids))).lastrowid
 def price(self,i,v):
  with self.db() as c:
   if c.execute('UPDATE packages SET price=? WHERE id=?',(integer(v,1,10**12),i)).rowcount!=1: raise Failure('پکیج یافت نشد.')
 def set_package(self,i,active):
  with self.db() as c:
   if c.execute('UPDATE packages SET active=? WHERE id=?',(int(active),i)).rowcount!=1: raise Failure('پکیج یافت نشد.')
 def custom(self,kind,amount):
  if kind not in ('gb','user'): raise Failure('نوع تعرفه نامعتبر است.')
  rate=self.get('pricegb' if kind=='gb' else 'priceuser'); minimum=self.get('mingb' if kind=='gb' else 'minusers')
  if not rate: raise Failure('تعرفه هنوز فعال نشده.')
  n=integer(amount,max(1,minimum),1000000)
  price=n*rate
  if price>10**12: raise Failure('مبلغ خارج از محدوده است.')
  return dict(name='پنل دلخواه',gb=n if kind=='gb' else 0,users=n if kind=='user' else 0,devices=self.get('devices'),days=self.get('days'),inbounds=self.get('inbounds')),price
 def order(self,u,kind,spec,price,*,wallet=False,expected=None):
  if self.isblocked(u): raise Failure('حساب شما مسدود است.')
  if kind not in ('trial','purchase'): raise Failure('نوع سفارش نامعتبر.')
  with self.db() as c:
   c.execute('BEGIN IMMEDIATE')
   if c.execute('SELECT 1 FROM users WHERE id=? AND blocked=1',(u,)).fetchone(): raise Failure('حساب شما مسدود است.')
   if spec.get('operation'):
    if kind!='purchase':raise Failure('نوع سفارش نامعتبر.')
    fresh,cost=sales_plus.addon_quote(self,u,spec['parent'],spec['operation'],spec['gb'])
    if fresh!=spec or cost!=price:raise Failure('تعرفه تمدید تغییر کرده؛ دوباره انتخاب کنید.')
   elif spec.get('product_id'):
    mode=spec['mode']; catalog.require(self,'trial' if kind=='trial' else 'buy'); amount=spec.get('gb',0) if mode=='gb' else spec.get('users',0) if mode=='user' else 0
    if (kind=='trial')!=(mode in ('trial','config_trial')): raise Failure('نوع خرید نامعتبر.')
    fresh,cost=catalog.Catalog(self).quote(spec['product_id'],mode,amount)
    if fresh!=spec or cost!=price: raise Failure('مشخصات محصول تغییر کرده؛ دوباره انتخاب کنید.')
   if kind=='trial':
    isconfig=spec.get('mode')=='config_trial'; mode='config_trial' if isconfig else 'trial'
    if not self.get('config_trial_enabled' if isconfig else 'trial_enabled'): raise Failure('این نوع تست غیرفعال است.')
    if (isconfig or spec.get('product_id')) and not self.get('auto_trials'): raise Failure('ساخت خودکار تست هنوز فعال نشده.')
    scope=catalog.trial_scope(c,spec)
    exempt=u in (self.get('admins') or []) or c.execute('SELECT 1 FROM rls_roles WHERE uid=?',(u,)).fetchone()
    if not exempt:
     cutoff=c.execute('SELECT coalesce(max(through_id),0) FROM trial_resets WHERE uid IN (0,?)',(u,)).fetchone()[0]
     trials=c.execute("SELECT id,spec,status,expires FROM orders WHERE uid=? AND kind='trial' AND status!='rejected' AND id>?",(u,cutoff)).fetchall()
     same=[]
     for r in trials:
      previous=json.loads(r['spec'])
      if catalog.trial_scope(c,previous)==scope:same.append((r,previous))
     quota=self.get('config_trialmax' if isconfig else 'trialmax')
     if len(same)>=quota: raise Failure('سهمیه تست این نوع پنل تمام شده.')
     now=int(time.time())
     if any(r['status'] in ('pending','review','provisioning') or (r['status']=='fulfilled' and (not r['expires'] or r['expires']>now or previous.get('auto_trial'))) for r,previous in same): raise Failure('یک تست فعال یا در حال بررسی از این نوع دارید.')
    spec={**spec,'trial_scope':scope}
    if self.get('auto_trials'):
     if not self.get('live_provision'): raise Failure('ساخت زنده غیرفعال است.')
     # Optional trial caps: 0 means no cap; expiration is always bounded.
     hours=integer(spec.get('hours') or 24,1,168)
     spec={**spec,'gb':integer(spec.get('gb') or 0,0,10**6),'users':integer(spec.get('users') or 0,0,10**6),'devices':integer(spec.get('devices') or 0,0,10000),'hours':hours,'days':max(1,(hours+23)//24)}
   else:
    if price<=0: raise Failure('قیمت نامعتبر.')
    if c.execute("SELECT count(*) FROM orders WHERE uid=? AND status IN ('awaiting_receipt','pending','provisioning','review')",(u,)).fetchone()[0]>=5: raise Failure('ابتدا سفارش‌های قبلی را تکمیل کنید.')
   if kind=='trial' and self.get('auto_trials'): spec={**spec,'auto_trial':True}
   base=price; coupon=''
   if kind=='purchase':
    sales_plus.stock(c,spec)
    price,base,coupon=sales_plus.quote(c,u,spec,price)
    if expected is not None and price!=expected: raise Failure('قیمت یا تخفیف تغییر کرده؛ دوباره انتخاب کنید.')
    if wallet and not self.get('live_provision'): raise Failure('ساخت زنده خاموش است.')
    if spec.get('product_id') and not spec.get('operation') and catalog.Catalog(self).product(spec['product_id']).get('payg'):
     store_tools.check_payg(self,price)
   i=c.execute('INSERT INTO orders(uid,kind,spec,price,status,created) VALUES(?,?,?,?,?,?)',(u,kind,json.dumps(spec,ensure_ascii=False),price,'pending' if kind=='trial' or wallet else 'awaiting_receipt',int(time.time()))).lastrowid
   if kind=='purchase': sales_plus.record_payment(c,i,u,'wallet' if wallet else 'receipt',price,base,coupon)
   if kind=='purchase' and not spec.get('operation'):store_tools.record_source(c,self,u,i,spec.get('product_id'))
  self.event('trial' if kind=='trial' else 'purchase',f'سفارش #{i} | کاربر {u} | {price:,} تومان'); return i
 def reset_trials(self,uid=0):
  uid=integer(uid,0,10**14)
  with self.db() as c:
   c.execute('BEGIN IMMEDIATE')
   if uid and not c.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise Failure('کاربر پیدا نشد.')
   cutoff=c.execute('SELECT coalesce(max(id),0) FROM orders').fetchone()[0]
   c.execute('INSERT INTO trial_resets VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET through_id=excluded.through_id',(uid,cutoff))
  self.event('admin',f'ریست سهمیه تست: {uid or "همه کاربران"}')
 def receipt(self,u,i,fid,image_key=None):
  with self.db() as c:
   if c.execute("UPDATE orders SET receipt=?, status='pending' WHERE id=? AND uid=? AND status='awaiting_receipt'",(fid,i,u)).rowcount!=1: raise Failure('سفارش قابل دریافت رسید نیست.')
   c.execute('INSERT OR REPLACE INTO rls_receipt_images VALUES(?,?,?)',(i,str(image_key or '')[:256],int(time.time())))
  self.event('receipt',f'رسید سفارش #{i} | کاربر {u}'); return i
 def find_order(self,i):
  rows=self.rows('SELECT * FROM orders WHERE id=?',(i,));
  if not rows: raise Failure('سفارش پیدا نشد.')
  return rows[0]
 def transition(self,i,old,new,**data):
  if any(k not in ('account','expires','notified') for k in data): raise ValueError('bad column')
  with self.db() as c:
   fields={'status':new,**data}; sql=','.join(k+'=?' for k in fields)
   if c.execute(f'UPDATE orders SET {sql} WHERE id=? AND status=?',(*fields.values(),i,old)).rowcount!=1: raise Failure('وضعیت سفارش تغییر کرده؛ دوباره بررسی کنید.')
   sales_plus.after_transition(c,i,new)
 def once(self,i):
  with self.db() as c: return c.execute('INSERT OR IGNORE INTO updates VALUES(?)',(i,)).rowcount==1
 def stats(self):
  return self.rows("""SELECT (SELECT count(*) FROM users) AS users, count(*) AS orders,
   count(CASE WHEN status IN ('pending','review') THEN 1 END) AS pending,
   coalesce(sum(CASE WHEN kind='purchase' AND status='fulfilled' THEN price ELSE 0 END),0) AS revenue
   FROM orders""")[0]
def integer(v,lo=0,hi=10**12): return int(numeric(str(v),lo,hi))
def ids_valid(ids):
 if isinstance(ids,str): ids=ids.replace(',',' ').split()
 if len(ids)>200: raise Failure('تعداد کانفیگ زیاد است.')
 return list(dict.fromkeys(str(integer(x,1,10**9)) for x in ids))
def password_hash(p,salt=None):
 salt=salt or secrets.token_hex(16); return salt+':'+hashlib.scrypt(p.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
def password_ok(p,d):
 try: return hmac.compare_digest(password_hash(p,d.split(':')[0]),d)
 except (ValueError,TypeError): return False
class Bridge:
 def __init__(self,store): self.s=store
 @contextlib.contextmanager
 def lock(self):
  with open(self.s.path+'.panel.lock','a') as lock:
   fcntl.flock(lock,fcntl.LOCK_EX)
   yield
 def panel(self,server_id=0):
  target=sales_plus.server(self.s,server_id)
  if not target['url']: raise Failure('پنل متصل نشده.')
  return Panel(target['url'],ROOT/('panel.cookies' if not server_id else f'panel-{server_id}.cookies'))
 def form(self,server_id=0):
  p=self.panel(server_id) if server_id else self.panel(); f,d=p.reseller_form(); return p,f,d
 def authorize_extra(self,title,url,username,password,otp):
  title=title.strip()[:60]; url=baseurl(url)
  if not title or url==self.s.get('panel_url'): raise Failure('نام یا آدرس سرور دوم نامعتبر است.')
  with self.lock():
   old=self.s.rows('SELECT id FROM rls_servers WHERE url=?',(url,))
   temp=ROOT/('panel-candidate-'+secrets.token_hex(8)+'.cookies')
   try:
    p=Panel(url,temp); p.authorize(username,password,otp,verify=p.reseller_form)
    with self.s.db() as c:
     i=old[0]['id'] if old else c.execute('INSERT INTO rls_servers(name,url) VALUES(?,?)',(title,url)).lastrowid
     os.replace(temp,ROOT/f'panel-{i}.cookies')
     c.execute('UPDATE rls_servers SET name=? WHERE id=?',(title,i))
   finally:temp.unlink(missing_ok=True)
   return i
 def authorize(self,username,password,otp,url=None):
  with self.lock():
   new=baseurl(url) if url else self.s.get('panel_url')
   if not new: raise Failure('آدرس پنل لازم است.')
   if new==self.s.get('panel_url'):
    p=self.panel(); p.authorize(username,password,otp,verify=p.reseller_form); return
   # On changing panel, disable live creation before replacing the verified session.
   # Existing orders/pkgs may target old inbound IDs; explicit revalidation is required.
   if self.s.rows('SELECT id FROM orders LIMIT 1'): raise Failure('برای جلوگیری از انتقال اشتباه سفارش‌ها، تغییر مقصد بعد از ثبت سفارش در این نسخه مجاز نیست. برای مهاجرت پنل با پشتیبانی تماس بگیرید.')
   temp=ROOT/('panel-candidate-'+secrets.token_hex(8)+'.cookies')
   try:
    p=Panel(new,temp); p.authorize(username,password,otp,verify=p.reseller_form)
    self.s.set('live_provision',False)
    os.replace(temp,ROOT/'panel.cookies')
    with self.s.db() as c:
     c.executemany('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',[(k,json.dumps(v)) for k,v in [('panel_url',new),('inbounds',[]),('pricegb',0),('priceuser',0),('trial_enabled',False),('auto_trials',False),('config_trial_enabled',False)]])
     c.execute('UPDATE packages SET active=0')
     for r in c.execute('SELECT id,data FROM products').fetchall():
      data=json.loads(r['data']); data['active']=False; data['inbounds']=[]; c.execute('UPDATE products SET data=? WHERE id=?',(json.dumps(data),r['id']))
   finally: temp.unlink(missing_ok=True)
 def configs(self,server_id=0):
  with self.lock():
   _,f,_=self.form(server_id) if server_id else self.form(); return [(x['value'],x.parent.get_text(' ',strip=True)) for x in f.select('input[name="inbounds"][value]')]
 @staticmethod
 def account_name(o): return 'rls'+str(o['id'])+'u'+str(o['uid'])[-8:]
 def trial_account(self,p,o,missing_ok=False):
  username=self.account_name(o); page,path=p.load('/resellers')
  if path!='/resellers' or not page.select_one('a[href="/resellers/new"]'): raise Failure('فهرست نمایندگان قابل بررسی نیست.')
  rows=[a for a in page.select('a[href^="/resellers/"] .ltr') if a.get_text(strip=True)==username]
  if not rows and missing_ok: return None
  if len(rows)!=1: raise Failure('حساب تست به‌صورت یکتا پیدا نشد.')
  a=rows[0].find_parent('a'); link=a['href']; tr=a.find_parent('tr')
  if not re.fullmatch(r'/resellers/[0-9]+',link) or not tr or not any(x.get_text(strip=True)=='RedLineSales order #'+str(o['id']) for x in tr.select('.tiny')): raise Failure('مالکیت حساب تست تأیید نشد.')
  return link
 def trial_form(self,p,link):
  pg,path=p.load(link)
  f=next((x for x in pg.find_all('form') if x.select_one('input[name="enabled"]') and x.select_one('select[name="billing"]') and x.select_one('input[name="note"]')),None)
  if path!=link or not f: raise Failure('فرم ویرایش تست پیدا نشد.')
  d=form_values(f); require_csrf(d); return f,d
 def expire_trial(self,o):
  with self.lock():
   sid=json.loads(o.get('spec','{}')).get('server_id',0); p=self.panel(sid) if sid else self.panel(); link=self.trial_account(p,o)
   f,d=self.trial_form(p,link)
   if one(d,'note')!='RedLineSales order #'+str(o['id']): raise Failure('مالکیت حساب تست تأیید نشد.')
   if 'enabled' in d:
    p.load(link,replace(d,{'enabled':None,'password':None})); _,fresh=self.trial_form(p,link)
    if 'enabled' in fresh: raise Failure('غیرفعال‌سازی تست تایید نشد.')
 def trial_config(self,o):
  with self.lock():
   spec=json.loads(o['spec']); sid=spec.get('server_id',0); p=self.panel(sid) if sid else self.panel(); link=self.trial_account(p,o); rid=link.rsplit('/',1)[1]
   # Isolated temporary reseller owns this test user. Confirm selected inbounds.
   f,d=self.trial_form(p,link)
   if 'allinb' in d or set(d.get('inbounds',[]))!=set(spec['inbounds']): raise Failure('کانفیگ‌های حساب تست مطابق محصول نیست.')
   pg,path=p.load('/users'); f=pg.select_one('form[action="/users/new"]')
   if path!='/users' or not f: raise Failure('فرم ساخت کاربر تست در دسترس نیست.')
   d=form_values(f); require_csrf(d)
   if not f.select_one(f'select[name="reseller"] option[value="{rid}"]'): raise Failure('نماینده موقت در فرم کاربر پیدا نشد.')
   name='rlstest'+str(o['id']); note='RedLineSales trial #'+str(o['id'])
   p.load('/users/new',replace(d,dict(reseller=rid,name=name,template='',gb=spec['gb'],days=max(1,(spec['hours']+23)//24),devices=spec['devices'],onfirst=None,note=note,count=1)))
   pg,path=p.load('/users?'+__import__('urllib.parse',fromlist=['urlencode']).urlencode({'q':name,'r':rid}))
   rows=[a.find_parent('tr') for a in pg.select('a[href^="/users/"] .ltr') if a.get_text(strip=True)==name]
   if path!='/users' or len(rows)!=1 or not rows[0] or not any(x.get_text(strip=True)==note for x in rows[0].select('.tiny')): raise Failure('ساخت کاربر تست تایید نشد.')
   btn=rows[0].select_one('[data-copy]'); url=btn.get('data-copy','') if btn else ''
   u=urlsplit(url)
   if u.scheme!='https' or not u.hostname or u.username or u.password: raise Failure('لینک HTTPS تست پیدا نشد.')
   return url
 def add_credit(self,parent,o):
  spec=json.loads(o['spec']); sid=spec.get('server_id',0); marker='RedLineSales credit order #'+str(o['id'])
  if parent['account']!=self.account_name(parent):raise Failure('مالکیت حساب قبلی از طریق ربات تأیید نشد.')
  with self.lock():
   p=self.panel(sid) if sid else self.panel()
   link=self.trial_account(p,parent)
   _,d=self.trial_form(p,link)
   if one(d,'note')!='RedLineSales order #'+str(parent['id']) or one(d,'billing') not in ('usage','sale'):raise Failure('حساب مناسب افزایش اعتبار نیست.')
   def posted(pg):
    return any(x.find(string=lambda t:t and t.strip()==marker) for x in pg.select('ul.list-plain li span.small'))
   pg,path=p.load(link)
   if path!=link:raise Failure('فرم نماینده یافت نشد.')
   if posted(pg):return parent['account']
   f=pg.find('form',attrs={'action':link+'/credit'})
   if not f or not f.select_one('input[name="gb"]') or not f.select_one('select[name="dir"] option[value="add"]') or not f.select_one('input[name="note"]'):raise Failure('فرم افزایش اعتبار سازگار نیست.')
   fields=form_values(f);require_csrf(fields)
   p.load(link+'/credit',replace(fields,{'gb':integer(spec['gb'],1,10**6),'dir':'add','note':marker}))
   fresh,path=p.load(link)
   if path!=link or not posted(fresh):raise Failure('ثبت افزایش حجم قابل تأیید نیست؛ تکرار خودکار ممنوع.')
   return parent['account']
 def provision(self,o):
  with self.lock(): return self._provision(o)
 def _provision(self,o):
  if not self.s.get('live_provision'): raise Failure('ساخت زنده خاموش است.')
  spec=json.loads(o['spec']); sid=spec.get('server_id',0); p,f,d=self.form(sid) if sid else self.form(); allowed=option_ids(f,'inbounds'); ids=ids_valid(spec['inbounds'])
  if not ids or any(i not in allowed for i in ids): raise Failure('کانفیگ مجاز انتخاب نشده یا تغییر کرده.')
  username=self.account_name(o); password=secrets.token_urlsafe(18)
  page,path=p.load('/resellers')
  if path!='/resellers' or not page.select_one('a[href="/resellers/new"]'): raise Failure('فهرست نمایندگان قابل بررسی نیست.')
  def present(pg): return any(a.get_text(' ',strip=True)==username or a.select_one('.ltr') and a.select_one('.ltr').get_text(strip=True)==username for a in pg.select('a[href^="/resellers/"]'))
  if present(page): raise Failure('حساب از قبل موجود است؛ نیاز به بررسی دستی.')
  if spec.get('auto_trial') and page.select_one('form[action="/resellers/autonew"] input[name="on"][value="0"]'): raise Failure('افزودن خودکار کانفیگ به همه نمایندگان فعال است؛ تست ایزوله ممکن نیست.')
  changes=dict(username=username,password=password,billing='usage' if spec['gb'] else 'unlimited',credit=spec['gb'],maxclients=spec['users'],maxdevices=spec['devices'],maxdays=spec['days'],inbounds=ids,allinb=None,nocap=None,enabled='on',note='RedLineSales order #'+str(o['id']))
  # Never automatically retry a POST with an ambiguous result.
  p.load('/resellers/new',replace(d,changes)); pg,path=p.load('/resellers')
  if path!='/resellers' or not present(pg): raise Failure('ساخت حساب تأیید نشد؛ بررسی دستی لازم است.')
  if spec.get('auto_trial'):
   link=self.trial_account(p,o); _,fresh=self.trial_form(p,link)
   if 'allinb' in fresh or set(fresh.get('inbounds',[]))!=set(ids) or 'enabled' not in fresh: raise Failure('تنظیمات حساب تست تایید نشد.')
  return username,password
class Service:
 def __init__(self,s,t,admins,bridge=None):
  self.s=s; self.t=t; self.admins=set(admins); self.bridge=bridge or Bridge(s); self.states={}; self.spam=store_tools.SpamGate()
 def send(self,u,text,k=None): self.t.send(u,text,k)
 def approve(self,i):
  o=self.s.find_order(i)
  if o['kind']=='topup':
   o=sales_plus.approve_topup(self.s,i); self.s.event('payment',f'شارژ کیف پول #{i} تأیید شد.')
   try:self.send(o['uid'],sales_plus.msg(self.s,'topup_ok',price=f"{o['price']:,}"))
   except Exception:self.s.event('error',f'اطلاع‌رسانی شارژ #{i} ناموفق بود.')
   return
  if o['status']!='pending' or (o['kind']=='purchase' and not o['receipt'] and sales_plus.method(self.s,i)!='wallet'): raise Failure('سفارش آماده تأیید نیست.')
  if self.s.isblocked(o['uid']): raise Failure('کاربر مسدود است.')
  if o['kind']=='trial': raise Failure('تست فقط با تحویل دستی مجاز است؛ غیرفعال‌سازی خودکار در این نسخه پیاده نشده.')
  if not self.s.get('live_provision'): raise Failure('ساخت زنده خاموش است؛ از تحویل دستی استفاده کنید.')
  self.s.transition(i,'pending','provisioning')
  spec=json.loads(o['spec'])
  try:
   if spec.get('operation'):username=self.bridge.add_credit(self.s.find_order(spec['parent']),o);pw=''
   else:username,pw=self.bridge.provision(o)
  except Exception:
   self.s.transition(i,'provisioning','review'); self.s.event('error',f'ساخت سفارش #{i} نیازمند بررسی دستی است.'); raise Failure('نتیجه ساخت نامشخص است؛ تکرار خودکار ممنوع. پنل را بررسی کنید.') from None
  spec=json.loads(o['spec']); valid=spec.get('valid_days',0)
  exp=int(time.time())+valid*86400 if valid else 0
  self.s.transition(i,'provisioning','fulfilled',account=username,expires=exp)
  self.s.event('payment' if o['kind']=='purchase' else 'trial',f'تحویل سفارش #{i} | {o["price"]:,} تومان')
  try:
   if spec.get('operation'):self.send(o['uid'],sales_plus.msg(self.s,'addon_ok',gb=spec['gb'],username=username,id=i))
   else:self.send(o['uid'],sales_plus.msg(self.s,'approved',url=sales_plus.server(self.s,spec.get('server_id',0))['url'],username=username,password=pw))
  except Exception: self.s.event('error',f'ارسال مشخصات سفارش #{i} ناموفق؛ مدیر رمز جدید تنظیم کند.')
 def auto_trial(self,i):
  o=self.s.find_order(i); spec=json.loads(o['spec'])
  if o['kind']!='trial' or not spec.get('auto_trial') or o['status']!='pending': raise Failure('درخواست تست خودکار معتبر نیست.')
  if self.s.isblocked(o['uid']) or not self.s.get('auto_trials') or not self.s.get('live_provision') or not self.s.get('config_trial_enabled' if spec.get('mode')=='config_trial' else 'trial_enabled'):
   self.s.transition(i,'pending','rejected'); self.s.event('trial',f'تست #{i} پیش از ساخت لغو شد؛ امکان تست فعال نیست.'); raise Failure('امکان تست فعال نیست.')
  exp=int(time.time())+spec['hours']*3600
  self.s.transition(i,'pending','provisioning',expires=exp,account=Bridge.account_name(o))
  try:
   username,pw=self.bridge.provision(o)
   isconfig=spec.get('mode')=='config_trial'
   msg=sales_plus.msg(self.s,'config_ready',url=self.bridge.trial_config(o)) if isconfig else sales_plus.msg(self.s,'trial_ready',url=sales_plus.server(self.s,spec.get('server_id',0))['url'],username=username,password=pw)
   self.s.transition(i,'provisioning','fulfilled',account=username)
  except Exception:
   self.s.transition(i,'provisioning','review'); self.s.event('error',f'ساخت تست #{i} نامشخص؛ تکرار خودکار انجام نشد.')
   raise Failure('ساخت تست ناموفق بود. نتیجه برای پشتیبانی ثبت شد.') from None
  self.s.event('trial',f'تست #{i} خودکار تحویل شد.')
  try: self.send(o['uid'],msg+'\n'+sales_plus.msg(self.s,'trial_duration',hours=spec['hours'],gb=spec['gb'] or 'نامحدود'))
  except Exception: self.s.event('error',f'ارسال مشخصات تست #{i} ناموفق بود.')
 def manual(self,i,account):
  if not re.fullmatch(r'[A-Za-z0-9_.-]{1,60}',account): raise Failure('نام حساب نامعتبر است.')
  o=self.s.find_order(i)
  if json.loads(o['spec']).get('auto_trial'): raise Failure('تست خودکار را دستی تحویل ندهید؛ ابتدا وضعیت واقعی را بررسی کنید.')
  if o['kind']=='topup' or json.loads(o['spec']).get('operation') or o['status'] not in ('pending','review') or self.s.isblocked(o['uid']): raise Failure('سفارش قابل تحویل نیست.')
  exp=int(time.time())+json.loads(o['spec']).get('hours',0)*3600 if o['kind']=='trial' else 0
  self.s.transition(i,o['status'],'fulfilled',account=account,expires=exp); self.s.event('payment' if o['kind']=='purchase' else 'trial',f'تحویل دستی #{i} | {o["price"]:,} تومان'); self.send(o['uid'],f'سفارش #{i} تأیید شد. برای دریافت مشخصات با پشتیبانی تماس بگیرید.')
 def find_review_account(self,i):
  if not store_tools.on(self.s,'reconcile'):raise Failure('بررسی سفارش خاموش است.')
  o=self.s.find_order(i); spec=json.loads(o['spec'])
  if o['status']!='review' or o['kind']!='purchase' or spec.get('operation') or self.s.isblocked(o['uid']):
   raise Failure('این سفارش نیازمند بررسی دستی است.')
  sid=spec.get('server_id',0)
  with self.bridge.lock():
   panel=self.bridge.panel(sid) if sid else self.bridge.panel()
   link=self.bridge.trial_account(panel,o,missing_ok=True)
   if not link:raise Failure('حساب با نشانهٔ این سفارش پیدا نشد. وضعیت را دستی بررسی کنید.')
   _, fields=self.bridge.trial_form(panel,link)
   if one(fields,'note')!='RedLineSales order #'+str(i) or 'enabled' not in fields:
    raise Failure('حساب فعال با مالکیت تأییدشده پیدا نشد.')
  return o
 def finish_review(self,o):
  username=self.bridge.account_name(o); spec=json.loads(o['spec']); days=spec.get('valid_days',0)
  self.s.transition(o['id'],'review','fulfilled',account=username,expires=int(time.time())+days*86400 if days else 0)
  self.s.event('payment',f'تحویل پس از بررسی سفارش #{o["id"]}')
  try:self.send(o['uid'],f'سفارش #{o["id"]} تأیید و تحویل شد.\nنام کاربری: {username}\nاز «پنل‌های من» یا پشتیبانی برای دریافت راهنمای ورود استفاده کنید.')
  except Exception:self.s.event('error',f'اطلاع‌رسانی تحویل سفارش #{o["id"]} ناموفق بود.')
 def reject(self,i):
  o=self.s.find_order(i)
  if json.loads(o['spec']).get('auto_trial'): raise Failure('تست خودکار را رد نکنید؛ ابتدا وضعیت واقعی را بررسی کنید.')
  if o['status'] not in ('pending','awaiting_receipt'): raise Failure('سفارش قابل رد نیست.')
  self.s.transition(i,o['status'],'rejected'); self.s.event('admin',f'رد سفارش #{i}'); self.send(o['uid'],sales_plus.msg(self.s,'rejected',id=i,reason='رد توسط مدیر'))
 def group_info(self,group):
  if not re.fullmatch(r'-100[0-9]{3,15}',str(group)): raise Failure('شناسه سوپرگروه باید با -100 شروع شود.')
  g=self.t.call('getChat',chat_id=group)
  if g.get('type')!='supergroup' or not g.get('is_forum') or g.get('username'): raise Failure('گروه باید خصوصی، سوپرگروه و دارای Topics باشد.')
  me=self.t.call('getMe')
  m=self.t.call('getChatMember',chat_id=group,user_id=me['id'])
  if m.get('status')!='administrator' or not m.get('can_manage_topics'): raise Failure('ربات باید مدیر گروه باشد و مجوز Manage Topics داشته باشد.')
  return str(g.get('title','گروه خصوصی'))[:100]
 def set_group(self,group):
  group=int(group)
  with self.s.report_lock():
   title=self.group_info(group)
   old_group=self.s.get('group')
   if old_group!=group:
    # Do not forward old customers' receipts into a newly selected group.
    with self.s.db() as c:
     c.executemany('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',[(k,json.dumps(v)) for k,v in [('group',group),('topics',{})]])
     if old_group: c.execute('UPDATE events SET sent=2 WHERE sent=0')
   return title
 def topics(self):
  with self.s.report_lock():
   group=self.s.get('group'); topics=self.s.get('topics')
   if not group: raise Failure('شناسه گروه را تنظیم کنید.')
   self.group_info(group)
   for key,title in TOPICS.items():
    if key not in topics and key not in (self.s.get('disabled_reports') or []):
     topics[key]=self.t.call('createForumTopic',chat_id=group,name=title)['message_thread_id']; self.s.set('topics',topics)
 def test_report(self,key):
  with self.s.report_lock():
   group=self.s.get('group'); self.group_info(group)
   thread=self.s.get('topics').get(key)
   if key not in TOPICS or not thread: raise Failure('ابتدا تاپیک مورد نظر را ایجاد کنید.')
   self.t.call('sendMessage',chat_id=group,message_thread_id=thread,text='✅ RedLine Sales | گزارش آزمایشی — '+TOPICS[key])
 def flush(self):
  with self.s.report_lock():
   group=self.s.get('group'); topics=self.s.get('topics')
   if not group or not topics: return
   disabled=set(self.s.get('disabled_reports') or [])
   categories=[key for key,thread in topics.items() if thread and key not in disabled]
   if disabled:
    with self.s.db() as c:
     c.executemany('UPDATE events SET sent=2 WHERE sent=0 AND category=?',((key,) for key in disabled))
   if not categories:return
   placeholders=','.join('?' for _ in categories)
   events=self.s.rows(f'SELECT * FROM events WHERE sent=0 AND category IN ({placeholders}) ORDER BY id LIMIT 30',categories)
   if not events:return
   g=self.t.call('getChat',chat_id=group)
   if g.get('type')!='supergroup' or not g.get('is_forum') or g.get('username'): return
   for e in events:
    thread=topics[e['category']]
    try:
     self.t.call('sendMessage',chat_id=group,message_thread_id=thread,text=e['body'])
     if e['category']=='receipt':
      match=re.search(r'#(\d+)',e['body']); o=self.s.find_order(int(match[1])); receipt_plus.photo(self,group,o,thread)
     with self.s.db() as c: c.execute('UPDATE events SET sent=1 WHERE id=?',(e['id'],))
    except Exception: break
 def expiry(self):
  for o in self.s.rows("SELECT * FROM orders WHERE kind='trial' AND status IN ('fulfilled','review','provisioning') AND expires>0 AND expires<=?",(int(time.time()),)):
   spec=json.loads(o['spec'])
   if spec.get('auto_trial'):
    try:
     self.bridge.expire_trial(o); self.s.transition(o['id'],o['status'],'expired',notified=1); self.s.event('expiry',f'تست #{o["id"]} منقضی و غیرفعال شد.')
    except Exception:
     if not o['notified']:
      self.s.event('error',f'قطع تست #{o["id"]} ناموفق؛ تلاش مجدد انجام می‌شود. در صورت نیاز در پنل اصلی بررسی کنید.')
      with self.s.db() as c: c.execute('UPDATE orders SET notified=1 WHERE id=?',(o['id'],))
   elif not o['notified'] and o['status']=='fulfilled':
    self.s.event('expiry',f'تست قدیمی #{o["id"]} پایان یافت؛ مدیر باید در پنل اصلی غیرفعال کند.')
    with self.s.db() as c: c.execute('UPDATE orders SET notified=1 WHERE id=?',(o['id'],))
 def membership(self,u):
  channel=self.s.get('channel')
  if channel and u not in self.admins:
   m=self.t.call('getChatMember',chat_id=channel,user_id=u)
   if m.get('status') not in ('creator','administrator','member') and not (m.get('status')=='restricted' and m.get('is_member')): raise Failure('ابتدا عضو کانال شوید: https://t.me/'+channel[1:])
 def order_prompt(self,u,i):
  o=self.s.find_order(i); self.states[u]=('receipt',i); catalog.inline(self,u,sales_plus.msg(self.s,'pay_prompt',id=i,price=f'{o["price"]:,}',card=self.s.get('card'),holder=self.s.get('holder')),[catalog.back()])
 def handle(self,update):
  if 'callback_query' in update:
   q=update['callback_query']; u=q.get('from',{}).get('id'); m=q.get('message',{}); chat=m.get('chat',{})
   if u and chat.get('type')=='private' and chat.get('id')==u:
    decision,wait=self.spam.check(self,u)
    if decision=='warn':receipt_plus.ack(self,q,f'لطفاً {wait} ثانیه صبر کنید.',True)
    if decision!='allow':return
   if q.get('data','').startswith('p:'):
    if self.s.once(update['update_id']): receipt_plus.cb(self,q)
    return
   if not u or chat.get('type')!='private' or chat.get('id')!=u or not self.s.once(update['update_id']): return
   try: self.t.call('answerCallbackQuery',callback_query_id=q['id'])
   except Exception: pass
   self.s.user(u)
   if self.s.isblocked(u) and u not in self.admins: return
   self._catalog_edit=(u,m.get('message_id')) if m.get('message_id') else None
   try: catalog.callback(self,u,q.get('data',''))
   except (Failure,ValueError,KeyError,IndexError,sqlite3.IntegrityError) as e: self.send(u,str(e) if isinstance(e,Failure) else 'گزینه یا ورودی نامعتبر.')
   except Exception: self.s.event('error',f'خطا در دکمه کاربر {u}'); self.send(u,'خطای غیرمنتظره؛ دوباره وضعیت را بررسی کنید.')
   finally: self._catalog_edit=None
   return
  m=update.get('message',{}); u=m.get('from',{}).get('id'); chat=m.get('chat',{}); text=m.get('text','').strip(); photo=m.get('photo')
  if not u or chat.get('type')!='private' or chat.get('id')!=u: return
  if abs(time.time()-m.get('date',0))>600: return
  decision,wait=self.spam.check(self,u)
  if decision=='warn':
   try:self.send(u,f'لطفاً {wait} ثانیه صبر کنید.')
   except Failure:pass
  if decision!='allow':return
  if not self.s.once(update['update_id']): return
  self.s.user(u)
  if self.s.isblocked(u) and u not in self.admins: self.send(u,'حساب شما مسدود است.'); return
  if self.states.get(u,('',))[0]=='plus_emoji' and u in self.admins:
   ent=next((x for x in m.get('entities',[]) if x.get('type')=='custom_emoji' and x.get('custom_emoji_id')),None)
   if ent:text=ent['custom_emoji_id']
  if self.states.get(u,('',))[0]=='spam_exempt' and u in self.admins:
   origin=m.get('forward_origin') or {}
   if origin.get('type')=='user' and origin.get('sender_user',{}).get('id'):
    text=str(origin['sender_user']['id']);photo=None
  try: self.dispatch(u,text,photo)
  except (Failure,sqlite3.IntegrityError,ValueError,IndexError) as e: self.send(u,str(e) if isinstance(e,Failure) else 'ورودی نامعتبر یا تکراری است.')
  except Exception: self.s.event('error',f'خطا در پردازش کاربر {u}'); self.send(u,'خطای غیرمنتظره؛ دوباره وضعیت سفارش را بررسی کنید.')
 def dispatch(self,u,t,photo=None):
  if receipt_plus.text(self,u,t,photo): return
  if catalog.text(self,u,t,photo): return
  if t in ('/start','🏠 فروشگاه','/cancel'):
   self.states.pop(u,None)
   if t=='/start': self.s.event('start',f'استارت | کاربر {u}')
   self.send(u,self.s.get('welcome'),MENU); return
  if t=='/id': self.send(u,str(u)); return
  if t=='/admin':
   if u not in self.admins: raise Failure('دسترسی ندارید.')
   self.send(u,'🔴 RedLine | مدیریت فروش',ADMIN); return
  if photo:
   st=self.states.get(u)
   if not st or st[0]!='receipt': raise Failure('ابتدا /receipt شماره سفارش را بزنید.')
   i=self.s.receipt(u,st[1],photo[-1]['file_id'],photo[-1].get('file_unique_id')); self.states.pop(u,None); catalog.inline(self,u,sales_plus.msg(self.s,'receipt_received',id=i),[catalog.back()]); receipt_plus.notify_receipt(self,i); return
  if t.startswith('/receipt '):
   i=integer(t.split()[1],1); o=self.s.find_order(i)
   if o['uid']!=u or o['status']!='awaiting_receipt': raise Failure('سفارش قابل دسترسی نیست.')
   self.order_prompt(u,i); return
  if t in ('🛒 خرید نمایندگی','/buy'):
   rows=self.s.rows('SELECT * FROM packages WHERE active=1'); self.send(u,'\n'.join(f'{r["name"]} | {r["price"]:,} تومان | /buy_{r["id"]}' for r in rows) or 'پکیج فعال وجود ندارد.'); return
  if t.startswith('/buy_'):
   self.membership(u)
   if not self.s.get('card'): raise Failure('پرداخت هنوز تنظیم نشده.')
   rows=self.s.rows('SELECT * FROM packages WHERE active=1 AND id=?',(integer(t[5:],1),))
   if not rows: raise Failure('پکیج فعال نیست.')
   r=rows[0]; spec={k:r[k] for k in ('name','gb','users','devices','days')}; spec['inbounds']=json.loads(r['inbounds']); self.states[u]=('quote',spec,r['price']); self.send(u,f'{spec["name"]} | {r["price"]:,} تومان\nبرای ثبت /confirm بزنید.'); return
  if t in ('🎨 پنل دلخواه','/custom'):
   self.send(u,'/custom gb 500  — پنل حجمی\n/custom user 50 — ترافیک نامحدود با سقف کاربر\nقیمت هر گیگ: '+str(self.s.get('pricegb'))+' | هر کاربر: '+str(self.s.get('priceuser'))); return
  if t.startswith('/custom '):
   self.membership(u)
   if not self.s.get('card'): raise Failure('پرداخت تنظیم نشده.')
   _,kind,n=t.split(); spec,price=self.s.custom(kind,n); self.states[u]=('quote',spec,price); self.send(u,f'قیمت: {price:,} تومان\nبرای ثبت /confirm بزنید.'); return
  if t=='/confirm':
   self.membership(u)
   st=self.states.pop(u,None)
   if not st or st[0]!='quote': raise Failure('ابتدا پکیج انتخاب کنید.')
   self.order_prompt(u,self.s.order(u,'purchase',st[1],st[2])); return
  if t in ('🎁 پنل تست','/trial'):
   self.membership(u)
   spec=dict(name='تست',gb=self.s.get('trialgb'),users=self.s.get('trialusers'),devices=self.s.get('devices'),days=self.s.get('days'),hours=self.s.get('trialhours'),inbounds=self.s.get('inbounds')); i=self.s.order(u,'trial',spec,0); self.send(u,f'درخواست تست #{i} ثبت شد؛ منتظر تأیید مدیر بمانید.'); return
  if t in ('📋 سفارش‌های من','/orders'):
   self.send(u,'\n'.join(f'#{o["id"]} | {o["status"]} | {o["price"]:,} تومان' for o in self.s.rows('SELECT * FROM orders WHERE uid=? ORDER BY id DESC LIMIT 20',(u,))) or 'سفارشی ندارید.'); return
  if t in ('💬 پشتیبانی','/support'): store_tools.support_menu(self,u); self.s.event('support',f'درخواست پشتیبانی {u}'); return
  if t=='📘 راهنما': self.send(u,'پکیج را انتخاب کنید، قیمت را تأیید کنید و رسید را ارسال کنید. تست خودکار پس از فعال‌سازی مدیر قابل دریافت است.'); return
  if u not in self.admins: return
  if t in ('📊 آمار','/stats'): self.send(u,str(self.s.stats()),ADMIN); return
  if t in ('📦 تعرفه‌ها','➕ پکیج جدید','⚙️ تنظیم تعرفه'):
   self.send(u,'/set key value برای تنظیمات (کلیدها: '+', '.join(SET_LABELS)+')\n/package نام|گیگ|کاربر|قیمت|دستگاه|روز|شناسه کانفیگ با فاصله\n/rate 2000 15000 10 5  (گیگ، کاربر، حداقل گیگ، حداقل کاربر)\n/active 1 0 (شناسه پکیج، وضعیت)\n'+str(self.s.rows('SELECT * FROM packages LIMIT 20'))[:2000],ADMIN); return
  if t.startswith('/package '):
   args=t[9:].split('|')
   if len(args)!=7: raise Failure('هفت فیلد لازم است.')
   ids=ids_valid(args[-1]); allowed={x for x,n in self.bridge.configs()} if ids else set()
   if not set(ids)<=allowed: raise Failure('کانفیگ نامعتبر.')
   self.s.add_package(*args); self.send(u,'پکیج ذخیره شد.'); return
  if t.startswith('/set '):
   _,k,v=t.split(' ',2)
   if k in ('live_provision','inbounds'): raise Failure('از وب یا /configs استفاده کنید.')
   self.s.set(k,validate_setting(k,v)); self.send(u,'تنظیم ذخیره شد.'); return
  if t.startswith('/price '):
   _,i,v=t.split(); self.s.price(integer(i,1),v); self.send(u,'قیمت ذخیره شد.'); return
  if t.startswith('/rate '):
   vals=t.split()[1:]
   if len(vals)!=4: raise Failure('چهار عدد وارد کنید.')
   vals=[integer(x,0 if i<2 else 1,10**9) for i,x in enumerate(vals)]
   for k,v in zip(('pricegb','priceuser','mingb','minusers'),vals): self.s.set(k,v)
   self.send(u,'تعرفه‌ها ثبت شدند.'); return
  if t.startswith('/active '): _,i,a=t.split(); self.s.set_package(integer(i,1),integer(a,0,1)); self.send(u,'وضعیت ذخیره شد.'); return
  if t in ('🔌 کانفیگ‌ها','/configs'): self.send(u,'\n'.join(f'{i} — {n}' for i,n in self.bridge.configs())+'\n/configs 1 2 برای انتخاب'); return
  if t.startswith('/configs '):
   ids=ids_valid(t[9:]); allowed={i for i,n in self.bridge.configs()}
   if not ids or not set(ids)<=allowed: raise Failure('شناسه کانفیگ نامعتبر است.')
   self.s.set('inbounds',ids); self.send(u,'کانفیگ‌ها ذخیره شدند.'); return
  if t=='🔗 اتصال پنل': self.send(u,'آدرس پنل: '+str(self.s.get('panel_url'))+'\nاز وب مدیریت یا SSH: redline-sales authorize و redline-sales check. رمز پنل را در تلگرام ارسال نکنید.'); return
  if t in ('🧾 سفارش‌های باز','🎁 تست‌ها'):
   rows=self.s.rows("SELECT * FROM orders WHERE status IN ('pending','review') ORDER BY id DESC LIMIT 20"); self.send(u,'\n'.join(f'#{o["id"]} | {o["kind"]} | {o["price"]:,} | {o["status"]}\n/review {o["id"]}' for o in rows) or 'موردی نیست.'); return
  if t.startswith('/review '):
   o=self.s.find_order(integer(t.split()[1],1)); self.send(u,f'#{o["id"]} | {o["uid"]} | {o["price"]:,} | {o["status"]}\n{json.loads(o["spec"])}\n/approve {o["id"]}\n/reject {o["id"]}\n/manual {o["id"]} username')
   if o['receipt']: receipt_plus.photo(self,u,o); return
   return
  if t.startswith(('/approve ','/reject ','/manual ')):
   parts=t.split(); i=integer(parts[1],1); self.states[u]=('adminconfirm',parts); self.send(u,'برای تأیید نهایی /yes بزنید. /cancel برای لغو.'); return
  if t=='/yes':
   st=self.states.pop(u,None)
   if not st or st[0]!='adminconfirm': raise Failure('عملیات معلق ندارید.')
   p=st[1]; i=integer(p[1],1)
   if p[0]=='/approve': self.approve(i)
   elif p[0]=='/reject': self.reject(i)
   else: self.manual(i,p[2])
   self.send(u,'انجام شد.'); return
  if t=='📣 گزارش‌ها': self.send(u,'/group -100123... (گروه خصوصی تاپیک‌دار)\n/topics (ایجاد تاپیک‌ها)'); return
  if t.startswith('/group '):
   self.set_group(int(t.split()[1]))
   self.send(u,'گروه ثبت شد. /topics'); return
  if t=='/topics': self.topics(); self.send(u,'تاپیک‌ها آماده شدند.'); return
  if t=='🚫 مسدودسازی': self.send(u,'/block 12345\n/unblock 12345'); return
  if t.startswith(('/block ','/unblock ')):
   target=integer(t.split()[1],1)
   if target in self.admins: raise Failure('مدیر قابل مسدودسازی نیست.')
   self.s.block(target,t.startswith('/block ')); self.send(u,'ثبت شد.'); return
  self.send(u,'/admin برای منوی مدیریت',ADMIN)

def prompt(text):
 return '\033[1;36m➜ '+text+'\033[0m' if sys.stdout.isatty() else text

def configure(s):
 print('\033[1;31m══ REDLINE SALES | CONFIGURATION ══\033[0m')
 token=getpass.getpass(prompt('New BotFather token (blank = keep): ')).strip()
 if token: Telegram(token); s.set('bot_token',token)
 if not s.get('bot_token'): raise Failure('توکن لازم است.')
 ids=input(prompt('Admin Telegram numeric IDs (space separated; blank = keep): ')).strip()
 if ids: s.set('admins',[integer(i,1,10**14) for i in ids.split()])
 if not s.get('admins'): raise Failure('حداقل یک مدیر لازم است.')
 url=input(prompt('RedLinePanel HTTPS root (blank = keep): ')).strip()
 if url:
  url=baseurl(url)
  if url!=s.get('panel_url'):
   if s.rows('SELECT id FROM orders LIMIT 1'): raise Failure('تغییر مقصد پس از ثبت سفارش مجاز نیست؛ ابتدا مهاجرت امن انجام دهید.')
   (ROOT/'panel.cookies').unlink(missing_ok=True); s.set('live_provision',False); s.set('auto_trials',False); s.set('config_trial_enabled',False); s.set('panel_url',url)
 change_password(s,required=False)
 web_access.configure_access(s,ROOT)
 if not s.get('csrf_secret'): s.set('csrf_secret',secrets.token_hex(32))
 print('Configuration saved. Run authorize, check, start.')

def change_password(s,required=True):
 pw=getpass.getpass(prompt('Web admin password (>=6 chars; blank = keep): '))
 if pw:
  if len(pw)<6 or len(pw)>256 or pw!=getpass.getpass(prompt('Repeat web password: ')): raise Failure('رمز معتبر نیست یا مطابقت ندارد.')
  s.set('web_hash',password_hash(pw))
 if not s.get('web_hash'): raise Failure('رمز وب لازم است.')
 if required and not pw: raise Failure('Enter a new password.')

def validate_setting(k,v):
 if k in ('pricegb','priceuser'): return integer(v,0,10**9)
 if k in ('mingb','minusers','trialgb','trialusers'): return integer(v,1,1000000)
 if k in ('devices','days'): return integer(v,0,3650)
 if k=='trialhours': return integer(v,1,168)
 if k=='trialmax': return integer(v,1,10)
 if k in ('trial_enabled','live_provision','auto_trials','config_trial_enabled'): return bool(integer(v,0,1))
 if k=='inbounds': return ids_valid(v)
 if k=='card':
  v=v.strip().replace(' ','').replace('-','')
  if v and not re.fullmatch(r'[0-9]{16}',v): raise Failure('شماره کارت باید ۱۶ رقم باشد.')
  return v
 if k=='support':
  v=v.strip()
  if v and not re.fullmatch(r'https://t\.me/[A-Za-z0-9_]{5,32}',v): raise Failure('لینک تلگرام نامعتبر.')
  return v
 if k=='channel':
  if v and not re.fullmatch(r'@[A-Za-z0-9_]{5,32}',v): raise Failure('آیدی کانال نامعتبر.')
  return v
 if k in ('holder','welcome'): return v.strip()[:500]
 raise Failure('تنظیم نامعتبر.')
SET_LABELS={'pricegb':'قیمت هر گیگ','priceuser':'قیمت هر کاربر','mingb':'حداقل گیگ','minusers':'حداقل کاربر','devices':'سقف دستگاه','days':'سقف مدت کاربر (روز)','inbounds':'شناسه کانفیگ‌ها','trialgb':'حجم تست','trialusers':'سقف کاربر تست','trialhours':'مدت تست (ساعت)','trialmax':'سهمیه پنل تست هر نفر','auto_trials':'ساخت و انقضای خودکار تست (آزمایشی)','config_trial_enabled':'کانفیگ تست','config_trialmax':'سهمیه کانفیگ تست هر نفر','config_trialgb':'حجم کانفیگ تست (گیگ)','config_trialdays':'مدت کانفیگ تست (روز)','trial_enabled':'درخواست تست (۱/۰)','card':'شماره کارت','holder':'نام صاحب کارت','support':'لینک پشتیبانی','welcome':'پیام خوشامد','channel':'کانال عضویت اجباری (اختیاری)','live_provision':'ساخت زنده حساب خرید (۱/۰؛ آزمایشی)'}

def esc(s): return html.escape(str(s),quote=True)
def csrf(s): return hmac.new(s.get('csrf_secret').encode(),b'web-admin-v1',hashlib.sha256).hexdigest()
NAV=[('/', '◈','داشبورد'),('/connection','↔','اتصال پنل'),('/categories','▤','دسته‌بندی‌ها'),('/products','▦','محصولات و تعرفه'),('/storefront','✧','ظاهر فروشگاه'),('/rates','◉','تنظیمات قدیمی'),('/packages','▦','پکیج‌های قدیمی'),('/payments','▤','پرداخت و رسید'),('/trials','◇','پنل تست'),('/orders','▣','سفارش‌ها'),('/users','♙','کاربران'),('/reports','▥','گزارش‌ها'),('/bot','✦','تنظیمات ربات'),('/help','؟','راهنما')]
NAV+=plus_web.NAV
NAV.append((tools_web.PATH,'⚙','امکانات فروشگاه'))
TITLES={p:t for p,_,t in NAV}
GROUPS={'/rates':('pricegb','priceuser','mingb','minusers','devices','days','inbounds','live_provision'),'/payments':('card','holder'),'/trials':('trialgb','trialusers','trialhours','trialmax','trial_enabled'),'/bot':('support','welcome','channel')}
FIELD_NAMES={**SET_LABELS,'name':'نام پکیج','gb':'حجم (گیگ)','users':'سقف کاربران','price':'قیمت (تومان)','ids':'شناسه کانفیگ‌ها'}
def input_field(k,v):
 label=esc(FIELD_NAMES.get(k,k))
 if k in ('trial_enabled','live_provision','auto_trials','config_trial_enabled'):
  return f'<label>{label}<select name="{k}"><option value="0" {"selected" if not int(v) else ""}>غیرفعال</option><option value="1" {"selected" if int(v) else ""}>فعال</option></select></label>'
 if k=='welcome': return f'<label>{label}<textarea name="{k}" rows="3">{esc(v)}</textarea></label>'
 return f'<label>{label}<input name="{esc(k)}" value="{esc(v)}" autocomplete="off"></label>'
def page(title,body,active='/'):
 def links(paths): return ''.join(f'<a href="{p}" class="{"selected" if p==active else ""}" {"aria-current=page" if p==active else ""}><span class="nav-icon">{i}</span>{t}</a>' for p,i,t in NAV if p in paths)
 nav=links(['/'])+'<div class="nav-group">فروشگاه</div>'+links(['/categories','/products','/storefront','/trials','/design',tools_web.PATH])+'<div class="nav-group">فروش و مشتریان</div>'+links(['/orders','/payments','/users','/business','/tickets-plus','/finance','/campaigns'])+'<div class="nav-group">اتصال و تنظیمات</div>'+links(['/connection','/reports','/bot','/help','/servers','/team','/maintenance'])+f'<details class="legacy-nav" {"open" if active in ("/rates","/packages") else ""}><summary>تنظیمات نسخه قدیم</summary>{links(["/rates","/packages"])}</details>'
 return f'''<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)} | RedLine Sales</title><link rel="icon" type="image/svg+xml" href="/logo.svg"><link rel="stylesheet" href="/style.css"></head><body><aside><div class="brand"><img src="/logo.svg" alt="RedLine"><div><b>RedLine<span>Sales</span></b><small>مدیریت فروش نمایندگی</small></div></div><div class="nav-label">محیط مدیریت</div><nav>{nav}</nav><div class="side-foot"><a href="/logout">خروج از حساب ↗</a><a href="https://t.me/RedLineVpn_Support">پشتیبانی پروژه ↗</a><small>v0.2.4</small></div></aside><main><header><div><div class="eyebrow">REDLINE / CONTROL CENTER</div><h1>{esc(title)}</h1><p>مرکز مدیریت ربات فروش نمایندگی</p></div><b class="pill">نسخه آزمایشی</b></header>{body}<footer>RedLine Sales · @RedLineVpn</footer></main></body></html>'''
def web_handler(service):
 s=service.s
 attempts={}; guard=threading.Lock(); slots=threading.BoundedSemaphore(4); sessions={}
 class H(BaseHTTPRequestHandler):
  def log_message(self,*a): pass
  def cookie(self,key):
   from http.cookies import SimpleCookie
   try:
    c=SimpleCookie(); c.load(self.headers.get('Cookie','')); return c[key].value if key in c else ''
   except Exception: return ''
  def cookie_header(self,key,value,age):
   return f'{key}={value}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict'+('; Secure' if web_access.settings(s)['mode']!='local' else '')
  def limited(self):
   ip=self.client_address[0]; now=time.monotonic()
   with guard:
    for key in list(attempts):
     if now-attempts[key][0]>=300: del attempts[key]
    return attempts.get(ip,(now,0))[1]>=5 or (ip not in attempts and len(attempts)>=4096)
  def verify_password(self,user,pw):
   if self.limited(): return False
   if not slots.acquire(blocking=False): return False
   try: ok=user=='admin' and 6<=len(pw)<=256 and password_ok(pw,s.get('web_hash'))
   finally: slots.release()
   ip=self.client_address[0]; now=time.monotonic()
   with guard:
    if ok: attempts.pop(ip,None)
    else:
     first,count=attempts.get(ip,(now,0)); attempts[ip]=(first,count+1)
   return ok
  def logged_in(self):
   token=self.cookie('rls_session'); now=time.monotonic()
   with guard:
    entry=sessions.get(token)
    if entry and entry[0]>now and entry[1]==s.get('web_hash'): return True
    if token: sessions.pop(token,None)
   return False
  def login_page(self,status=200,message=''):
   # Preserve the browser login nonce across background requests.
   nonce=self.cookie('rls_login')
   if not re.fullmatch(r'[A-Za-z0-9_-]{43}',nonce): nonce=secrets.token_urlsafe(32)
   self.extra_headers=[('Set-Cookie',self.cookie_header('rls_login',nonce,600))]
   msg=f'<p class="login-error" role="alert">{esc(message)}</p>' if message else ''
   self.respond(f'''<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>ورود | RedLine Sales</title><link rel="icon" type="image/svg+xml" href="/logo.svg"><link rel="stylesheet" href="/style.css"></head><body class="login-body"><div class="login-shell"><div class="login-intro"><img src="/logo.svg" alt="RedLine"><span class="eyebrow">REDLINE / CONTROL CENTER</span><h1>RedLine<span>Sales</span></h1><p>مرکز مدیریت فروش نمایندگی</p><div class="login-feature">محصولات و تعرفه‌ها</div><div class="login-feature">سفارش‌ها و گزارش‌های تلگرام</div><div class="login-feature">مدیریت کاربران و پنل تست</div></div><section class="login-card"><span class="eyebrow">ADMIN ACCESS</span><h2>ورود به حساب مدیریت</h2><p>برای ورود مشخصات وب‌پنل ربات را وارد کنید.</p>{msg}<form method="post" action="/login"><input type="hidden" name="nonce" value="{esc(nonce)}"><label>نام کاربری<input name="username" value="admin" required autocomplete="username" dir="ltr"></label><label>رمز عبور<input name="password" type="password" required minlength="6" maxlength="256" autocomplete="current-password" dir="ltr"></label><button>ورود به پنل</button></form><p class="login-help">رمز وب‌پنل با رمز پنل اصلی متفاوت است.</p><a href="https://t.me/RedLineVpn_Support">پشتیبانی پروژه ↗</a></section></div></body></html>''',status)
  def auth(self):
   if self.logged_in(): return True
   # Explicit Basic header for existing CLI clients, no browser popup challenge.
   if self.limited():
    self.extra_headers=[('Retry-After','300')]; self.respond('تلاش زیاد؛ ۵ دقیقه بعد تلاش کنید.',429); return False
   header=self.headers.get('Authorization','')
   if header.startswith('Basic ') and len(header)<=1024:
    import base64
    try:
     user,pw=base64.b64decode(header[6:],validate=True).decode().split(':',1)
     if self.verify_password(user,pw): return True
    except (ValueError,UnicodeError): pass
   self.login_page(401); return False
  def login_post(self):
   try:
    n=int(self.headers.get('Content-Length','0'))
    if not 0<n<=4096: raise ValueError()
    d={k:v[0] for k,v in parse_qs(self.rfile.read(n).decode(),keep_blank_values=True).items()}
    nonce=self.cookie('rls_login')
    if not nonce or not hmac.compare_digest(nonce,d.get('nonce','')): self.login_page(403,'صفحه ورود را دوباره باز کنید.'); return
    if self.limited(): self.login_page(429,'تلاش زیاد؛ ۵ دقیقه بعد تلاش کنید.'); return
    if not self.verify_password(d.get('username',''),d.get('password','')): self.login_page(401,'نام کاربری یا رمز عبور صحیح نیست.'); return
    token=secrets.token_urlsafe(32); now=time.monotonic()
    with guard:
     for k in list(sessions):
      if sessions[k][0]<=now: sessions.pop(k,None)
     sessions.pop(self.cookie('rls_session'),None)
     if len(sessions)>=1024: sessions.pop(next(iter(sessions)))
     sessions[token]=(now+28800,s.get('web_hash'))
    self.send_response(303); self.send_header('Location','/'); self.send_header('Set-Cookie',self.cookie_header('rls_session',token,28800)); self.send_header('Set-Cookie',self.cookie_header('rls_login','',0)); self.send_header('Cache-Control','no-store'); self.end_headers()
   except (ValueError,UnicodeError): self.login_page(400,'درخواست نامعتبر.')
  def respond(self,body,status=200,typ='text/html; charset=utf-8'):
   self.send_response(status);
   for k,v in getattr(self,'extra_headers',[]): self.send_header(k,v)
   self.send_header('Content-Type',typ); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('X-Frame-Options','DENY'); self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self'; img-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"); self.end_headers();
   if self.command!='HEAD': self.wfile.write(body.encode() if isinstance(body,str) else body)
  def do_HEAD(self):
   path=urlsplit(self.path).path
   if path in ('/login','/style.css','/logo.svg','/favicon.ico'): self.respond('',200); return
   if path not in (*TITLES,'/logout','/receipt'): self.respond('Not found',404); return
   if not self.auth(): return
   self.respond('',200)
  def do_GET(self):
   self._form_token=None
   path=urlsplit(self.path).path
   if path in ('/style.css','/logo.svg'):
    f=STATIC/path[1:]; self.respond(f.read_bytes(),typ='text/css' if f.suffix=='.css' else 'image/svg+xml'); return
   if path=='/login': self.login_page(); return
   if path=='/favicon.ico': self.respond((STATIC/'logo.svg').read_bytes(),typ='image/svg+xml'); return
   if path not in (*TITLES,'/logout','/receipt'): self.respond('Not found',404); return
   if not self.auth(): return
   if path=='/logout': self.respond(page('خروج',self.form('logout','<p>از حساب مدیریت خارج می‌شوید.</p>','خروج از حساب'))); return
   if path=='/receipt':
    try:
     i=integer(parse_qs(urlsplit(self.path).query).get('id',[''])[0],1)
     o=s.find_order(i)
     if not o['receipt']: raise Failure('رسید وجود ندارد.')
     data,typ=service.t.receipt_image(o['receipt']); self.respond(data,typ=typ)
    except (Failure,ValueError) as e: self.respond(page('خطای رسید',f'<section>{esc(str(e))}<p><a href="/orders">بازگشت</a></p></section>','/orders'),400)
    except Exception: self.respond('Receipt unavailable',502)
    return
   if path not in TITLES: self.respond('Not found',404); return
   try: self.respond(self.dashboard(path))
   except Exception: self.respond(page('خطا','<section>خطای داخلی؛ لاگ سرویس را بررسی کنید.</section>',path),500)
  def form(self,action,content,label='ذخیره',back='/'):
   token=getattr(self,'_form_token',None)
   if token is None:
    token=csrf(s); self._form_token=token
   return f'<form method="post" action="/action"><input type="hidden" name="csrf" value="{token}"><input type="hidden" name="action" value="{action}"><input type="hidden" name="back" value="{back}">{content}<button>{label}</button></form>'
  def dashboard(self,path='/'):
   body=''
   def form(a,c,l='ذخیره تغییرات'): return self.form(a,c,l,path)
   def card(title,content,desc=''): return f'<section><h2>{title}</h2>{f"<p>{desc}</p>" if desc else ""}{content}</section>'
   def field(k):
    v=s.get(k); return input_field(k,' '.join(v) if k=='inbounds' else int(v) if isinstance(v,bool) else v)
   if path=='/':
    st=s.stats()
    cards=''.join(f'<div class="stat tone-{i}"><small>{l}</small><strong>{st[k]:,}</strong><span>{d}</span></div>' for i,(k,l,d) in enumerate([('users','کاربران ربات','کل ثبت‌شده'),('orders','سفارش‌ها','تمام وضعیت‌ها'),('pending','نیازمند بررسی','در انتظار مدیر'),('revenue','فروش تحویل شده','تومان')]))
    body=f'<div class="hero"><div><span class="eyebrow">SALES WORKSPACE</span><h2>مدیریت فروش، از یک جا</h2><p>دسته‌بندی، محصول، کانفیگ و سفارش‌های ربات را مدیریت کنید.</p><a class="button" href="/products">مدیریت محصولات</a> <a class="button secondary" href="/orders">سفارش‌ها</a> <a class="button secondary" href="/help">شروع سریع</a></div><img src="/logo.svg" alt=""></div><div class="stats">{cards}</div><div class="split">'+card('اتصال پنل',f'<p class="ltr">{esc(s.get("panel_url") or "تنظیم نشده")}</p><a class="button secondary" href="/connection">بررسی اتصال</a>','آدرس تنظیم‌شده؛ اعتبار نشست هنوز بررسی نشده است.')+card('گزارش‌های تلگرام',f'<p>{len(s.get("topics"))} از {len(TOPICS)} تاپیک تنظیم شده</p><a class="button secondary" href="/reports">مدیریت گزارش‌ها</a>')+'</div>'
   elif path in plus_web.PATHS:
    body=plus_web.render(path,s,service,form)
   elif path==tools_web.PATH:
    body=tools_web.render(s,service,form)
   elif path in ('/categories','/products','/storefront'):
    body=catalog_web.render(path,s,service,form,parse_qs(urlsplit(self.path).query))
   elif path=='/connection':
    body=card('اتصال به پنل اصلی',f'<p class="ltr">{esc(s.get("panel_url") or "Not connected")}</p>'+form('authorize',f'<div class="fields"><label>آدرس HTTPS پنل اصلی<input name="panel_url" dir="ltr" value="{esc(s.get("panel_url") or "")}" required></label><label>نام کاربری مدیر کل<input name="username" required autocomplete="username"></label><label>رمز پنل<input type="password" name="password" required autocomplete="current-password"></label><label>کد 2FA در صورت نیاز<input name="otp" autocomplete="one-time-code" inputmode="numeric"></label></div>','ورود و اعتبارسنجی نشست')+form('check','','بررسی اتصال و دریافت کانفیگ‌ها'),'از حساب مدیر کل استفاده کنید. تغییر مقصد فقط پیش از ثبت اولین سفارش مجاز است؛ تعرفه‌ها، تست، ساخت زنده و پکیج‌ها تا تنظیم مجدد غیرفعال می‌شوند. کد ورود دومرحله‌ای اختیاری است.')
    body+=card('ساخت حساب نمایندگی',form('live_switch',input_field('live_provision',int(s.get('live_provision'))),'ذخیره وضعیت ساخت'),'فقط بعد از تست واقعی فعال کنید. در سفارش خرید، تأیید مدیر و رسید لازم است. کانفیگ‌ها از محصول همان سفارش خوانده می‌شوند.')
   elif path in GROUPS:
    descriptions={'/rates':'تنظیمات قدیمی برای حفظ اطلاعات باقی مانده‌اند؛ فروشگاه جدید از تعرفه‌های هر محصول استفاده می‌کند. ساخت زنده را از صفحه اتصال تنظیم کنید.','/payments':'شماره کارت و نام صاحب حساب در مرحله خرید برای مشتری ارسال می‌شوند. رسید به معنی تأیید بانکی نیست.','/trials':'سهمیه و محدودیت‌ها را تنظیم کنید. برای ساخت خودکار از بخش پایین استفاده کنید.','/bot':'متن خوشامدگویی، پشتیبانی و عضویت اجباری را تنظیم کنید.'}
    body=card(TITLES[path],form('settings','<div class="fields">'+''.join(field(k) for k in GROUPS[path])+'</div>'),descriptions[path])
    if path=='/bot':
     body+=card('امنیت وب‌پنل',form('web_password','<div class="fields"><label>رمز فعلی<input type="password" name="current" required autocomplete="current-password"></label><label>رمز جدید<input type="password" name="new" minlength="6" required autocomplete="new-password"></label><label>تکرار رمز<input type="password" name="repeat" minlength="6" required autocomplete="new-password"></label></div>','تغییر رمز')+form('backup','','تهیه بکاپ دیتابیس روی سرور'),'رمز جدید بعد از ذخیره برای ورود لازم است. بکاپ شامل توکن و اطلاعات حساس است.')
    if path=='/payments': body+=card('رسیدها','<p>برای مشاهده تصویر رسید، وارد سفارش‌ها شوید و دکمه مشاهده تصویر رسید را بزنید. قبل از تأیید، واریز را در حساب بانکی بررسی کنید.</p><a class="button secondary" href="/orders">مشاهده سفارش‌ها</a>')
    if path=='/rates': body+=card('کانفیگ‌های مجاز',form('check','','دریافت فهرست کانفیگ‌ها'),'شناسه‌های معتبر را با فاصله در فیلد کانفیگ وارد کنید.')
    if path=='/trials':
     body+=card('تست خودکار و کانفیگ تست',form('trial_automation','<div class="fields">'+''.join(input_field(k,int(s.get(k))) for k in ('auto_trials','config_trial_enabled','config_trialmax','config_trialgb','config_trialdays'))+'</div>','ذخیره تنظیمات تست خودکار'),'آزمایشی: ابتدا ساخت زنده را فعال و روی محصول محدود تست کنید. مدت تست پنل بر حسب ساعت در هر محصول و مدت کانفیگ بر حسب روز در این بخش است. تنظیمات تست پنل و کانفیگ جدا هستند.')
     body+=card('ریست سهمیه تست',form('reset_trials','<label>شناسه عددی کاربر (برای همه کاربران عدد ۰)<input name="id" type="number" min="0" required></label><label class="check"><input type="checkbox" name="confirm" value="1" required> دریافت تست جدید مجاز شود؛ تست‌های قبلی تا پایان اعتبار باقی می‌مانند و سوابق حذف نمی‌شوند.</label>','ریست سهمیه')+form('reset_trials','<input type="hidden" name="id" value="0"><label class="check"><input type="checkbox" name="confirm" value="1" required> دریافت تست جدید برای همه کاربران مجاز شود؛ تست‌های قبلی حذف نمی‌شوند.</label>','ریست همه کاربران'))
     body+=card('درخواست‌های تست','<a class="button secondary" href="/orders?kind=trial">مشاهده درخواست‌ها</a>')
   elif path=='/packages':
    body=card('ساخت پکیج',form('package','<div class="fields">'+''.join(input_field(k,v) for k,v in [('name',''),('gb',100),('users',0),('price',100000),('devices',2),('days',30),('ids',' '.join(s.get('inbounds')))])+'</div>','افزودن پکیج'),'پکیج‌های نسخه قدیمی حفظ شده‌اند اما در فروشگاه جدید نمایش داده نمی‌شوند. محصولات جدید را از بخش محصولات و تعرفه بسازید.')
    rows=s.rows('SELECT * FROM packages ORDER BY id DESC LIMIT 100'); items=''
    for r in rows:
     items+=f'<article><div class="item-head"><b>{esc(r["name"])} · #{r["id"]}</b><span class="tag {"green" if r["active"] else "muted"}">{"فعال" if r["active"] else "خاموش"}</span></div><p>{r["gb"]} GB | {r["users"]} کاربر | {r["price"]:,} تومان</p><div class="actions">'+form('active',f'<input type="hidden" name="id" value="{r["id"]}"><input type="hidden" name="active" value="{1-r["active"]}">','تغییر وضعیت')+form('price',f'<input type="hidden" name="id" value="{r["id"]}"><label>قیمت جدید<input name="price" value="{r["price"]}"></label>','ویرایش قیمت')+'</div></article>'
    body+=card('پکیج‌های ثبت‌شده',items or '<div class="empty">هنوز پکیجی ثبت نشده است.</div>')
   elif path=='/orders':
    filt=parse_qs(urlsplit(self.path).query).get('kind',[''])[0]; rows=s.rows('SELECT * FROM orders WHERE kind=? ORDER BY id DESC LIMIT 80',(filt,)) if filt in ('trial','purchase') else s.rows('SELECT * FROM orders ORDER BY id DESC LIMIT 80')
    cfg=store_tools.settings(s)
    if cfg['receipt_age']:rows.sort(key=lambda o:(0,-store_tools.receipt_age(s,o),o['id']) if receipt_plus.eligible(o) else (1,-o['id'],0))
    status_names={'awaiting_receipt':'منتظر رسید','pending':'منتظر تأیید','review':'بررسی دستی','provisioning':'در حال ساخت','fulfilled':'تحویل شده','rejected':'رد شده','expired':'منقضی و غیرفعال'}; items='<div class="actions"><a class="button secondary" href="/orders">همه</a><a class="button secondary" href="/orders?kind=purchase">خریدها</a><a class="button secondary" href="/orders?kind=trial">تست‌ها</a></div>'
    if not rows: items+='<div class="empty">سفارشی وجود ندارد.</div>'
    for o in rows:
     i=o['id']; items+=f'<article><div class="item-head"><b>#{i} · {"خرید" if o["kind"]=="purchase" else "شارژ کیف پول" if o["kind"]=="topup" else "تست"}</b><span class="tag {"green" if o["status"]=="fulfilled" else "amber"}">{esc(status_names.get(o["status"],o["status"]))}</span></div><p>{o["price"]:,} تومان | کاربر {o["uid"]} | رسید: {"دارد" if o["receipt"] else "ندارد"} | حساب: {esc(o["account"])}</p><details><summary>جزئیات سفارش</summary><small>{esc(o["spec"])}</small></details>'
     if o['receipt']: items+=f'<a class="button secondary" href="/receipt?id={i}" target="_blank" rel="noopener">مشاهده تصویر رسید</a>'
     if cfg['receipt_age'] and receipt_plus.eligible(o):
      age=store_tools.receipt_age(s,o); items+=f'<p>{"⚠️ " if age>=cfg["receipt_alert"] else ""}زمان انتظار: {age} دقیقه</p>'
     duplicate=store_tools.receipt_duplicate(s,o)
     if duplicate:items+=f'<p class="notice">تصویر مشابه رسید سفارش #{duplicate} است. واریز را بررسی کنید.</p>'
     if cfg['reconcile'] and o['status']=='review' and o['kind']=='purchase' and not json.loads(o['spec']).get('operation'):
      items+=form('review_lookup',tools_web.hidden('id',i),'بررسی حساب در پنل')
     if o['status']=='pending' and o['kind'] in ('purchase','topup'): items+=form('approve',f'<input type="hidden" name="id" value="{i}"><label class="check"><input type="checkbox" name="confirm" value="1" required> سفارش و واریز را بررسی کردم</label>','تأیید و ساخت')
     if o['kind']!='topup' and o['status'] in ('pending','review') and not json.loads(o['spec']).get('auto_trial') and not json.loads(o['spec']).get('operation'): items+=form('manual',f'<input type="hidden" name="id" value="{i}"><label>نام حساب ایجاد شده<input name="account" required></label><label class="check"><input type="checkbox" name="confirm" value="1" required> تحویل دستی را تأیید می‌کنم</label>','ثبت تحویل دستی')
     if o['status'] in ('pending','awaiting_receipt') and not json.loads(o['spec']).get('auto_trial'): items+=form('reject',f'<input type="hidden" name="id" value="{i}"><label class="check"><input type="checkbox" name="confirm" value="1" required> رد سفارش</label>','رد سفارش')
     items+='</article>'
    body=card('سفارش‌ها و رسیدها',items,'قبل از ساخت حساب، واریز را در بانک بررسی کنید. تصویر رسید با دکمه مشاهده در همین صفحه قابل دسترسی است.')
   elif path=='/users':
    items=''
    for u in s.rows('SELECT * FROM users ORDER BY created DESC LIMIT 80'):
     items+=f'<article><div class="item-head"><b dir="ltr">{u["id"]}</b><span class="tag {"muted" if u["blocked"] else "green"}">{"مسدود" if u["blocked"] else "فعال"}</span></div>'+form('block',f'<input type="hidden" name="id" value="{u["id"]}"><input type="hidden" name="value" value="{1-u["blocked"]}">','رفع مسدودی' if u['blocked'] else 'مسدود کردن')+'</article>'
    body=card('کاربران ربات',f'<p>تعداد معرفی‌های ثبت‌شده: {len(s.rows("SELECT uid FROM referrals"))}</p>'+(items or '<div class="empty">هنوز کاربری ثبت نشده است.</div>'))
   elif path=='/reports':
    topics=s.get('topics'); group=s.get('group')
    body=card('۱. اتصال گروه گزارش',form('set_group',f'<label>شناسه عددی گروه<input name="group" dir="ltr" value="{esc(group or "")}" placeholder="-100..." required></label>','بررسی و ذخیره گروه')+form('group_check','','تست دسترسی ربات'),'گروه خصوصی تاپیک‌دار بسازید، ربات را مدیر کنید و مجوز Manage Topics بدهید. هنگام تغییر گروه، گزارش‌های ارسال‌نشده گروه قبلی بایگانی می‌شوند.')
    body+=card('۲. مدیریت تاپیک‌ها','<div class="topic-grid">'+''.join(f'<div>{esc(t)} <span class="tag {"green" if k in topics else "muted"}">{"شناسه: "+str(topics[k]) if k in topics else "تنظیم نشده"}</span></div>' for k,t in TOPICS.items())+'</div>'+form('topics','','ایجاد تاپیک‌های باقی‌مانده')+form('report_test','<label>تاپیک آزمایشی<select name="topic">'+''.join(f'<option value="{k}">{esc(t)}</option>' for k,t in TOPICS.items())+'</select></label>','ارسال پیام آزمایشی'),'تاپیک‌های ثبت‌شده دوباره ساخته نمی‌شوند. خطای واقعی تلگرام در صورت شکست نمایش داده می‌شود.')
    items=''.join(f'<article><div class="item-head"><b>{esc(TOPICS.get(e["category"],e["category"]))}</b><span class="tag {"green" if e["sent"] else "amber"}">{"بایگانی" if e["sent"]==2 else "ارسال شده" if e["sent"] else "در صف"}</span></div><p>{esc(e["body"])}</p></article>' for e in s.rows('SELECT * FROM events ORDER BY id DESC LIMIT 100'))
    body+=card('فعال یا غیرفعال کردن گزارش‌ها',form('report_options',''.join(f'<label class="check"><input type="checkbox" name="report" value="{k}" {"checked" if k not in (s.get("disabled_reports") or []) else ""}>{esc(t)}</label>' for k,t in TOPICS.items()),'ذخیره گزارش‌های فعال'))
    body+=card('آخرین گزارش‌ها',items or '<div class="empty">گزارشی وجود ندارد.</div>')
   elif path=='/help':
    body=card('شروع سریع','<ol class="steps"><li>در بخش اتصال پنل، با حساب مدیر کل RedLinePanel وارد شوید و کانفیگ‌ها را بررسی کنید.</li><li>در دسته‌بندی‌ها یک دسته ایجاد کنید، سپس در محصولات قیمت، کانفیگ‌ها، تست و وضعیت انتشار را تنظیم کنید. در ظاهر فروشگاه دکمه‌ها را تغییر دهید.</li><li>در پرداخت، شماره کارت و نام صاحب کارت را ذخیره کنید.</li><li>در تلگرام /start را تست کنید؛ مدیر با /admin وارد منوی مدیریت می‌شود.</li><li>در گزارش‌ها شناسه گروه را ذخیره، دسترسی را تست، تاپیک‌ها را ایجاد و پیام آزمایشی ارسال کنید.</li><li>پس از بررسی سفارش و واریز، تحویل دستی یا ساخت آزمایشی را انجام دهید.</li></ol>')+card('دستورات SSH','<div class="commands">'+''.join(f'<div><code dir="ltr">redline-sales {c}</code><span>{t}</span></div>' for c,t in [('info','آدرس وب‌پنل'),('authorize','اتصال مدیر کل و ورود دومرحله‌ای'),('check','تست تلگرام و کانفیگ‌ها'),('set-group GROUP_ID','تنظیم گروه خصوصی'),('topics','ایجاد تاپیک‌ها'),('backup','پشتیبان دیتابیس'),('logs','مشاهده خطاها'),('restart','راه‌اندازی مجدد'),('password','تغییر رمز وب‌پنل')])+'</div>')+card('رفع اشکال و امنیت','<p>خطای نشست: با حساب مدیر کل و آدرس HTTPS ریشه پنل دوباره وارد شوید. کد 2FA را در فرم اتصال وارد کنید.</p><p>خطای کانفیگ: در پنل اصلی اتصال به 3X-UI و فهرست کانفیگ‌ها را بررسی کنید. ساخت خودکار را تا تست موفق فعال نکنید.</p><p>تست خودکار آزمایشی است و به نشست معتبر مدیر وابسته است؛ گزارش انقضا را بررسی کنید. از رمز قوی و HTTPS معتبر استفاده کنید و پورت وب را به IP مدیر محدود کنید. توکن، رمز و رسیدها را عمومی نکنید.</p><a class="button secondary" href="https://t.me/RedLineVpn">کانال و پشتیبانی</a>')
   return page(TITLES[path],body,path)
  def do_POST(self):
   self._form_token=None
   if self.path=='/login': self.login_post(); return
   if not self.auth(): return
   try:
    if self.path!='/action' or int(self.headers.get('Content-Length','0'))>524288: raise Failure('درخواست نامعتبر.')
    vals=parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode(),keep_blank_values=True); d={k:v[0] for k,v in vals.items()}
    if not hmac.compare_digest(d.get('csrf',''),csrf(s)): self.respond('Forbidden',403); return
    a=d.get('action'); back=d.get('back','/'); back=back if back in TITLES else '/'; i=lambda:integer(d['id'],1)
    if a=='logout':
     with guard: sessions.pop(self.cookie('rls_session'),None)
     self.send_response(303); self.send_header('Location','/login'); self.send_header('Set-Cookie',self.cookie_header('rls_session','',0)); self.end_headers(); return
    result=tools_web.action(a,s,service,d,vals,lambda action,body,label: self.form(action,body,label,back))
    if isinstance(result,str):self.respond(page('امکانات فروشگاه',result,back));return
    if result: pass
    elif plus_web.action(a,s,service,d,vals): pass
    elif catalog_web.action(a,s,service,d,vals): pass
    elif a=='trial_automation':
     auto=bool(integer(d['auto_trials'],0,1)); config=bool(integer(d['config_trial_enabled'],0,1))
     if config and not auto: raise Failure('برای کانفیگ تست، ساخت خودکار را فعال کنید.')
     if auto and not s.get('live_provision'): raise Failure('ابتدا ساخت زنده را در اتصال پنل فعال کنید.')
     values={'auto_trials':auto,'config_trial_enabled':config,'config_trialmax':integer(d['config_trialmax'],1,100),'config_trialgb':integer(d['config_trialgb'],1,100),'config_trialdays':integer(d['config_trialdays'],1,7)}
     with s.db() as c: c.executemany('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',[(k,json.dumps(v)) for k,v in values.items()])
    elif a=='reset_trials':
     if d.get('confirm')!='1': raise Failure('تأیید لازم است.')
     s.reset_trials(integer(d['id'],0,10**14))
    elif a=='settings':
     keys=GROUPS.get(back)
     if not keys: raise Failure('صفحه تنظیمات نامعتبر.')
     settings={k:validate_setting(k,d[k]) for k in keys}
     if back=='/rates':
      if settings['inbounds']:
       allowed={x for x,n in service.bridge.configs()}
       if not set(settings['inbounds'])<=allowed: raise Failure('کانفیگ نامعتبر است.')
      if settings['live_provision'] and not settings['inbounds'] and not catalog.Catalog(s).products(visible=True): raise Failure('برای ساخت زنده محصول فعال یا کانفیگ انتخاب کنید.')
     with s.db() as c:
      c.executemany('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',[(k,json.dumps(v)) for k,v in settings.items()])
    elif a=='package':
     ids=ids_valid(d['ids']); allowed={x for x,n in service.bridge.configs()} if ids else set()
     if not set(ids)<=allowed: raise Failure('کانفیگ نامعتبر.')
     s.add_package(d['name'],d['gb'],d['users'],d['price'],d['devices'],d['days'],ids)
    elif a=='active': s.set_package(i(),integer(d['active'],0,1))
    elif a=='price': s.price(i(),d['price'])
    elif a=='block':
     if i() in service.admins: raise Failure('مدیر قابل مسدودسازی نیست.')
     s.block(i(),integer(d['value'],0,1))
    elif a=='authorize':
     service.bridge.authorize(d['username'],d['password'],lambda:d.get('otp',''),d.get('panel_url'))
    elif a=='set_group':
     title=service.set_group(d['group']); s.event('admin','گروه گزارش تنظیم شد: '+title)
    elif a=='group_check':
     title=service.group_info(s.get('group')); self.respond(page('تست گروه',f'<section><p>✅ {esc(title)} — مجوز ساخت تاپیک تأیید شد.</p><a href="/reports">بازگشت</a></section>','/reports')); return
    elif a=='report_test':
     service.test_report(d['topic']); self.respond(page('تست گزارش','<section><p>✅ پیام آزمایشی به تاپیک انتخابی ارسال شد.</p><a href="/reports">بازگشت</a></section>','/reports')); return
    elif a=='report_options':
     selected=set(vals.get('report',[]))
     if not selected<=set(TOPICS): raise Failure('گزارش نامعتبر.')
     disabled=[k for k in TOPICS if k not in selected]
     with s.report_lock(), s.db() as c:
      c.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',('disabled_reports',json.dumps(disabled)))
      c.executemany('UPDATE events SET sent=2 WHERE sent=0 AND category=?',[(k,) for k in disabled])
    elif a=='topics': service.topics()
    elif a=='web_password':
     if not password_ok(d.get('current',''),s.get('web_hash')): raise Failure('رمز فعلی درست نیست.')
     pw=d.get('new','')
     if not 6<=len(pw)<=256 or pw!=d.get('repeat'): raise Failure('رمز جدید حداقل ۶ کاراکتر و تکرار آن یکسان باشد.')
     with s.db() as c: c.executemany('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',[(k,json.dumps(v)) for k,v in [('web_hash',password_hash(pw)),('csrf_secret',secrets.token_hex(32))]])
     self.respond(page('رمز تغییر کرد','<section>✅ رمز جدید ذخیره شد. برای ادامه با رمز جدید وارد شوید.<p><a href="/bot">بازگشت</a></p></section>','/bot')); return
    elif a=='backup':
     dest=sales_plus.backup(s)
     self.respond(page('پشتیبان',f'<section>✅ پشتیبان روی سرور ذخیره شد: <code>{esc(dest.name)}</code><p>این فایل حاوی اطلاعات محرمانه است.</p><a href="/bot">بازگشت</a></section>','/bot')); return
    elif a=='live_switch':
     value=validate_setting('live_provision',d['live_provision'])
     if value:
      products=catalog.Catalog(s).products(visible=True)
      if not products:raise Failure('ابتدا محصول فعال تنظیم کنید.')
      for p in products:
       sid=p.get('server_id',0); allowed={str(i) for i,_ in (service.bridge.configs(sid) if sid else service.bridge.configs())}
       if not p['inbounds'] or not set(p['inbounds'])<=allowed:raise Failure('کانفیگ محصول معتبر نیست.')
     s.set('live_provision',value)
    elif a=='check':
     configs=service.bridge.configs(); self.respond(page('کانفیگ‌ها','<section>'+''.join(f'<p>{esc(i)} — {esc(n)}</p>' for i,n in configs)+f'<a href="{back}">بازگشت</a></section>',back)); return
    elif a in ('approve','reject','manual'):
     if d.get('confirm')!='1': raise Failure('تأیید لازم است.')
     if a=='approve': service.approve(i())
     elif a=='reject': service.reject(i())
     else: service.manual(i(),d['account'])
    else: raise Failure('عملیات نامعتبر.')
    s.event('admin',f'عملیات وب: {a}'); self.send_response(303); self.send_header('Location',back); self.end_headers()
   except (Failure,ValueError,KeyError,sqlite3.IntegrityError) as e: self.respond(page('خطا',f'<section><p>{esc(str(e) if isinstance(e,Failure) else "ورودی نامعتبر یا تکراری")}</p><a href="{locals().get("back","/")}">بازگشت</a></section>'),400)
   except Exception: self.respond(page('خطا','<section>عملیات نامشخص؛ قبل از تکرار بررسی کنید. <a href="/">بازگشت</a></section>'),500)
 return H

def main():
 os.umask(0o077); ROOT.mkdir(parents=True,exist_ok=True); s=Store(ROOT/'sales.sqlite3')
 arg=argparse.ArgumentParser(); arg.add_argument('cmd',choices=['configure','authorize','check','run','topics','set-group','backup','restore','info','password','tls-import']); arg.add_argument('value',nargs='?'); a=arg.parse_args()
 if a.cmd=='configure': configure(s); return
 if a.cmd=='info': web_access.info(s,ROOT); return
 if a.cmd=='password': change_password(s); print('Password updated.'); return
 if a.cmd=='tls-import': web_access.import_cert(s,ROOT,sys.stdin.buffer.read(1024*1024)); print('TLS certificate imported. Restart service.'); return
 if a.cmd=='backup':
  print(sales_plus.backup(s)); return
 if a.cmd=='restore':
  with open(ROOT/'run.lock','a') as lock:
   fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
   if input('Restore may roll back wallet/order records. Type RESTORE: ')!='RESTORE':raise Failure('لغو شد.')
   print('Previous state:',sales_plus.restore(s,a.value or ''));return
 b=Bridge(s)
 if a.cmd=='authorize':
  b.authorize(input(prompt('Panel username: ')),getpass.getpass(prompt('Panel password: ')),lambda:getpass.getpass(prompt('2FA: '))); print('Authorized.'); return
 t=Telegram(s.get('bot_token') or ''); service=Service(s,t,s.get('admins') or [],b)
 if not service.admins: raise Failure('مدیر تنظیم نشده.')
 if a.cmd=='check':
  print('Telegram:',t.call('getMe')['username']); print('Panel configs:',b.configs())
  for target in sales_plus.servers(s)[1:]:
   try:print('Panel',target['id'],target['name'],':',b.configs(target['id']))
   except Failure as e:print('Panel',target['id'],':',str(e))
  return
 if a.cmd=='set-group':
  service.set_group(a.value); print('Group saved.'); return
 if a.cmd=='topics': service.topics(); print('Topics ready.'); return
 # One process owns the Telegram polling token. Public web requires TLS.
 import fcntl
 lock=open(ROOT/'run.lock','w'); fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 cfg=web_access.settings(s)
 ctx=web_access.context(ROOT/'web-tls.pem') if cfg['mode']!='local' else None
 server=web_access.WebServer(('127.0.0.1' if ctx is None else '0.0.0.0',cfg['port']),web_handler(service),ctx)
 threading.Thread(target=server.serve_forever,daemon=True).start()
 threading.Thread(target=store_tools.probe_servers,args=(service,),daemon=True).start()
 print('Web:',web_access.address(s),flush=True)
 # The report queue can spend several network round trips per event; it must
 # not prevent the polling thread from acknowledging storefront buttons.
 reports=Service(s,Telegram(s.get('bot_token')),service.admins,b)
 threading.Thread(target=background_notifications,args=(reports,),kwargs={'setup_commands':True},name='sales-notifications',daemon=True).start()
 orders=Service(s,Telegram(s.get('bot_token')),service.admins,b)
 threading.Thread(target=background_orders,args=(orders,),name='sales-orders',daemon=True).start()
 offset=0
 last_poll_error=-60
 while True:
  try:
   for u in t.call('getUpdates',offset=offset,timeout=20,allowed_updates=['message','callback_query']):
    offset=max(offset,u['update_id']+1)
    began=time.monotonic()
    try:service.handle(u)
    finally:
     elapsed=time.monotonic()-began
     if elapsed>=3:
      kind='button' if 'callback_query' in u else 'message'
      print(f'Bot slow {kind}: {elapsed:.1f}s',flush=True)
  except Exception as exc:
   now=time.monotonic()
   if now-last_poll_error>=60:
    message='Telegram getUpdates conflict (check for another running bot instance)' if isinstance(exc,Failure) and str(exc).startswith('Telegram HTTP 409:') else type(exc).__name__
    print('Bot polling/processing delayed:',message,flush=True)
    last_poll_error=now
   time.sleep(5)

def pending_orders(service):
 s=service.s
 trials=s.rows("SELECT id,spec FROM orders WHERE kind='trial' AND status='pending' ORDER BY id")
 automatic=[o['id'] for o in trials if json.loads(o['spec']).get('auto_trial')][:5]
 wallet=s.rows("""SELECT o.id FROM orders o JOIN rls_pay p ON p.order_id=o.id
                   WHERE p.method='wallet' AND o.kind='purchase' AND o.status='pending' ORDER BY o.id LIMIT 5""")
 for operation, identifiers in ((service.auto_trial, automatic), (service.approve, [o['id'] for o in wallet])):
  for i in identifiers:
   try: operation(i)
   except Failure: pass


def background_orders(service,stop=None):
 stop=stop if stop is not None else threading.Event()
 expiry_due=0
 while not stop.is_set():
  try:
   if time.monotonic()>=expiry_due:
    expiry_due=time.monotonic()+30
    service.expiry()
   pending_orders(service)
  except Exception as exc:print('Background orders delayed:',type(exc).__name__,flush=True)
  stop.wait(1)


def background_notifications(service,stop=None,setup_commands=False):
 stop=stop if stop is not None else threading.Event()
 if setup_commands:
  start={'command':'start','description':'فروشگاه'}
  commands=[start,{'command':'admin','description':'مدیریت فروش'},{'command':'cancel','description':'لغو عملیات'}]
  try: service.t.call('setMyCommands',commands=[start])
  except Failure: pass
  for admin in service.admins|{r['uid'] for r in service.s.rows('SELECT uid FROM rls_roles')}:
   try: service.t.call('setMyCommands',scope={'type':'chat','chat_id':admin},commands=commands)
   except Failure: pass
 while not stop.is_set():
  for fn in (service.flush,lambda:sales_plus.tick(service)):
   if stop.is_set():return
   try:fn()
   except Exception as exc:print('Background notification delayed:',type(exc).__name__,flush=True)
  stop.wait(10)
if __name__=='__main__':
 try: main()
 except (Failure,ValueError,OSError) as e: print(str(e),file=sys.stderr); sys.exit(1)
