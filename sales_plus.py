"""RedLineSales 0.2: transactional business features, independent of panel API."""
import json,re,time,secrets,sqlite3,html
from contextlib import closing
from pathlib import Path
from panel_adapter import Failure, numeric

def n(v,lo=0,hi=10**12): return int(numeric(str(v),lo,hi))
def now(): return int(time.time())
def schema(c):
 c.executescript("""
 CREATE TABLE IF NOT EXISTS rls_wallet(uid INTEGER PRIMARY KEY,balance INTEGER NOT NULL CHECK(balance>=0));
 CREATE TABLE IF NOT EXISTS rls_ledger(id INTEGER PRIMARY KEY,uid INTEGER NOT NULL,amount INTEGER NOT NULL,ref TEXT UNIQUE NOT NULL,created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_coupon(code TEXT PRIMARY KEY,kind TEXT NOT NULL,value INTEGER NOT NULL,expires INTEGER NOT NULL,lim INTEGER NOT NULL,active INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_user_coupon(uid INTEGER PRIMARY KEY,code TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_price(uid INTEGER NOT NULL,pid INTEGER NOT NULL,mode TEXT NOT NULL,price INTEGER NOT NULL,PRIMARY KEY(uid,pid,mode));
 CREATE TABLE IF NOT EXISTS rls_pay(order_id INTEGER PRIMARY KEY,method TEXT NOT NULL,coupon TEXT NOT NULL DEFAULT '',base INTEGER NOT NULL,discount INTEGER NOT NULL DEFAULT 0);
 CREATE TABLE IF NOT EXISTS rls_done(order_id INTEGER PRIMARY KEY,at INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_roles(uid INTEGER PRIMARY KEY,role TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_servers(id INTEGER PRIMARY KEY,name TEXT NOT NULL,url TEXT NOT NULL UNIQUE);
 CREATE TABLE IF NOT EXISTS rls_tickets(id INTEGER PRIMARY KEY,uid INTEGER NOT NULL,status TEXT NOT NULL,created INTEGER NOT NULL,subject TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_messages(id INTEGER PRIMARY KEY,ticket INTEGER NOT NULL,uid INTEGER NOT NULL,body TEXT NOT NULL,created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_campaigns(id INTEGER PRIMARY KEY,body TEXT NOT NULL,target TEXT NOT NULL,created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_delivery(campaign INTEGER NOT NULL,uid INTEGER NOT NULL,status TEXT NOT NULL,PRIMARY KEY(campaign,uid));
 CREATE TABLE IF NOT EXISTS rls_decisions(order_id INTEGER PRIMARY KEY,uid INTEGER NOT NULL,reason TEXT NOT NULL,created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS rls_reminders(order_id INTEGER NOT NULL,due INTEGER NOT NULL,PRIMARY KEY(order_id,due));
 CREATE TABLE IF NOT EXISTS rls_service_requests(id INTEGER PRIMARY KEY,uid INTEGER NOT NULL,order_id INTEGER NOT NULL,kind TEXT NOT NULL,status TEXT NOT NULL,created INTEGER NOT NULL);
 CREATE INDEX IF NOT EXISTS rls_order_lookup ON orders(uid,kind,status);
 CREATE INDEX IF NOT EXISTS rls_ledger_user ON rls_ledger(uid,id);
 CREATE INDEX IF NOT EXISTS rls_delivery_status ON rls_delivery(status,campaign);
 """)
 # Historical paid orders retain history; actual delivery dates were not tracked.
def balance(c,u):
 r=c.execute('SELECT balance FROM rls_wallet WHERE uid=?',(u,)).fetchone()
 return r[0] if r else 0
def funds(s,u):
 with s.db() as c:return balance(c,u)
def ledger(c,u,delta,ref):
 if c.execute('SELECT 1 FROM rls_ledger WHERE ref=?',(ref,)).fetchone(): return False
 old=balance(c,u); new=old+delta
 if not 0<=new<=10**15: raise Failure('موجودی کافی نیست یا از سقف مجاز عبور می‌کند.')
 c.execute('INSERT INTO rls_wallet VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET balance=excluded.balance',(u,new))
 c.execute('INSERT INTO rls_ledger(uid,amount,ref,created) VALUES(?,?,?,?)',(u,delta,ref,now()))
 return True
def adjust(s,u,delta,ref):
 with s.db() as c:
  c.execute('BEGIN IMMEDIATE')
  if not c.execute('SELECT 1 FROM users WHERE id=?',(u,)).fetchone():raise Failure('کاربر پیدا نشد.')
  ledger(c,u,delta,ref)
def code(v):
 v=str(v).strip().upper()
 if not re.fullmatch(r'[A-Z0-9_-]{2,30}',v):raise Failure('کد تخفیف باید ۲ تا ۳۰ حرف یا عدد انگلیسی باشد.')
 return v
def coupon_set(s,u,v):
 with s.db() as c:
  if v.strip()=='-':c.execute('DELETE FROM rls_user_coupon WHERE uid=?',(u,));return
  k=code(v); r=c.execute('SELECT * FROM rls_coupon WHERE code=? AND active=1',(k,)).fetchone()
  if not r or r['expires'] and r['expires']<=now():raise Failure('کد تخفیف معتبر نیست یا منقضی شده.')
  c.execute('INSERT INTO rls_user_coupon VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET code=excluded.code',(u,k))
def rate(c,u,spec,base):
 p=c.execute('SELECT price FROM rls_price WHERE uid=? AND pid=? AND mode=?',(u,spec.get('product_id',0),spec.get('mode',''))).fetchone()
 if not p:return base
 mode=spec.get('mode'); amount=spec.get('gb') if mode=='gb' else spec.get('users') if mode=='user' else 1
 return n(p[0]*amount,1)
def quote(c,u,spec,base,strict=True):
 base=rate(c,u,spec,base); r=c.execute('SELECT c.* FROM rls_user_coupon x JOIN rls_coupon c ON c.code=x.code WHERE x.uid=?',(u,)).fetchone()
 if not r:return base,base,''
 valid=r['active'] and (not r['expires'] or r['expires']>now())
 count=c.execute("SELECT COUNT(*) FROM rls_pay p JOIN orders o ON o.id=p.order_id WHERE p.coupon=? AND o.status!='rejected'",(r['code'],)).fetchone()[0]
 if not valid or (r['lim'] and count>=r['lim']):
  if strict:raise Failure('کد تخفیف دیگر قابل استفاده نیست؛ آن را از کیف پول حذف کنید.')
  return base,base,''
 discount=base*r['value']//100 if r['kind']=='percent' else r['value']
 return max(1,base-discount),base,r['code']
def quote_preview(s,u,spec,base):
 with s.db() as c:return quote(c,u,spec,base)
def stock_remaining(c,pid,limit):
 if not limit:return None
 total=sum(json.loads(r[0]).get('product_id')==pid and not json.loads(r[0]).get('operation') for r in c.execute("SELECT spec FROM orders WHERE kind='purchase' AND status!='rejected'"))
 return max(0,limit-total)
def stock(c,spec):
 if not spec.get('operation') and spec.get('product_id') and stock_remaining(c,spec['product_id'],spec.get('stock',0))==0:raise Failure('موجودی این محصول تمام شده.')
def record_payment(c,i,u,method,final,base,k):
 c.execute('INSERT INTO rls_pay VALUES(?,?,?,?,?)',(i,method,k,base,base-final))
 if method=='wallet':ledger(c,u,-final,'purchase:'+str(i))
def method(s,i):
 r=s.rows('SELECT method FROM rls_pay WHERE order_id=?',(i,))
 return r[0]['method'] if r else 'receipt'
def after_transition(c,i,new):
 o=c.execute('SELECT * FROM orders WHERE id=?',(i,)).fetchone()
 p=c.execute('SELECT * FROM rls_pay WHERE order_id=?',(i,)).fetchone()
 if new=='rejected' and p and p['method']=='wallet':ledger(c,o['uid'],o['price'],'refund:'+str(i))
 if new!='fulfilled':return
 if c.execute('INSERT OR IGNORE INTO rls_done VALUES(?,?)',(i,now())).rowcount!=1:return
 if o['kind']!='purchase':return
 spec=json.loads(o['spec'])
 if spec.get('operation')=='renew' and spec.get('renew_days',0):
  c.execute("UPDATE orders SET expires=max(expires,?)+? WHERE id=? AND uid=? AND status='fulfilled'",(now(),spec['renew_days']*86400,spec['parent'],o['uid']))
 rv=c.execute("SELECT v FROM settings WHERE k='referral_percent'").fetchone()
 percent=int(json.loads(rv[0])) if rv else 0
 ref=c.execute('SELECT referrer FROM referrals WHERE uid=?',(o['uid'],)).fetchone()
 if ref and ref[0]!=o['uid'] and percent and o['price']*percent//100:
  ledger(c,ref[0],o['price']*percent//100,'commission:'+str(i))
def topup(s,u,amount):
 amount=n(amount,1000,10**9)
 with s.db() as c:
  c.execute('BEGIN IMMEDIATE')
  if c.execute('SELECT 1 FROM users WHERE id=? AND blocked=1',(u,)).fetchone():raise Failure('حساب مسدود است.')
  if c.execute("SELECT 1 FROM orders WHERE uid=? AND kind='topup' AND status IN ('awaiting_receipt','pending')",(u,)).fetchone():raise Failure('ابتدا شارژ قبلی را تکمیل یا لغو کنید.')
  return c.execute("INSERT INTO orders(uid,kind,spec,price,status,created) VALUES(?,'topup','{}',?,'awaiting_receipt',?)",(u,amount,now())).lastrowid
def approve_topup(s,i):
 with s.db() as c:
  c.execute('BEGIN IMMEDIATE');o=c.execute('SELECT * FROM orders WHERE id=?',(i,)).fetchone()
  if not o or o['kind']!='topup' or o['status']!='pending' or not o['receipt']:raise Failure('درخواست شارژ قابل تأیید نیست.')
  ledger(c,o['uid'],o['price'],'topup:'+str(i))
  c.execute("UPDATE orders SET status='fulfilled' WHERE id=?",(i,))
  after_transition(c,i,'fulfilled')
 return dict(o)
def owner(a,u): return u in a.admins
def role(a,u):
 if owner(a,u):return 'owner'
 r=a.s.rows('SELECT role FROM rls_roles WHERE uid=?',(u,));return r[0]['role'] if r else ''
def can(a,u,cap):
 return role(a,u) in ('owner',cap)
def server(s,i=0):
 i=n(i,0,10**9)
 if not i:return {'id':0,'name':'پنل اصلی','url':s.get('panel_url')}
 r=s.rows('SELECT * FROM rls_servers WHERE id=?',(i,))
 if not r:raise Failure('سرور یافت نشد.')
 return r[0]
def servers(s):return [server(s)]+s.rows('SELECT * FROM rls_servers ORDER BY id')
def stats(s):
 t=now()
 with s.db() as c:
  return [(label,*c.execute("SELECT count(*),coalesce(sum(o.price),0) FROM orders o JOIN rls_done d ON d.order_id=o.id WHERE o.kind='purchase' AND o.status='fulfilled' AND d.at>=?",(t-days*86400,)).fetchone()) for label,days in [('۲۴ ساعت',1),('۷ روز',7),('۳۰ روز',30)]]
TEXTS={'welcome':'به فروشگاه خوش آمدید!','home_hint':'برای شروع، یکی از گزینه‌های زیر را انتخاب کنید.','receipt_received':'✅ رسید #{id} دریافت شد؛ منتظر تأیید مدیر باشید.','approved':'✅ پنل شما آماده است\n{url}\nنام کاربری: {username}\nرمز: {password}\nرمز را تغییر دهید.','rejected':'❌ سفارش #{id} رد شد.\nدلیل: {reason}','trial_ready':'🎁 پنل تست آماده است\n{url}\nنام کاربری: {username}\nرمز: {password}','config_ready':'🎁 کانفیگ تست آماده است\n{url}','trial_duration':'مدت: {hours} ساعت | حجم: {gb} گیگ','pay_prompt':'🧾 سفارش #{id} | مبلغ {price} تومان\nکارت: {card}\nبه نام: {holder}\nفقط عکس رسید را بفرستید.','topup_ok':'✅ کیف پول شما به مبلغ {price} تومان شارژ شد.','reminder':'⏰ اعتبار پنل سفارش #{id} نزدیک پایان است؛ از بخش پنل‌های من درخواست تمدید ثبت کنید.','ticket_saved':'✅ پیام پشتیبانی ثبت شد.','support_intro':'پیام خود را بنویسید تا پشتیبانی دریافت کند.'}
def msg(s,key,**vals):
 raw=(s.get('rls_texts') or {}).get(key,TEXTS[key])
 # Substitute only exact known placeholders, no format traversal.
 return re.sub(r'\{([a-z_]+)\}',lambda m:str(vals.get(m[1],m[0])),raw)[:3900]
def layouts(s,keys):
 saved=s.get('rls_layout')
 if isinstance(saved,list):
  out=[]; seen=set()
  for row in saved:
   if not isinstance(row,list):continue
   a=[k for k in row if k in keys and k not in seen]
   seen.update(a)
   if a:out.append(a)
  return out+[[k] for k in keys if k not in seen]
 return [[k for k in row if k in keys] for row in [('buy',),('guide','invite'),('trial',),('panels','orders'),('wallet','support'),('account',)]]
def validate_layout(raw,keys):
 rows=[line.strip().split() for line in raw.splitlines() if line.strip()]
 flat=[k for r in rows for k in r]
 if any(len(r)>4 for r in rows) or len(flat)!=len(set(flat)) or set(flat)!=set(keys):raise Failure('تمام کلیدها دقیقاً یک‌بار؛ حداکثر چهار دکمه در هر ردیف.')
 return rows
def ticket(s,u,text,i=0,actor=None):
 text=str(text).strip()[:3000]
 if not text:raise Failure('پیام خالی است.')
 with s.db() as c:
  c.execute('BEGIN IMMEDIATE')
  if not i:
   if c.execute("SELECT count(*) FROM rls_tickets WHERE uid=? AND status='open'",(u,)).fetchone()[0]>=5:raise Failure('حداکثر ۵ تیکت باز.')
   i=c.execute("INSERT INTO rls_tickets(uid,status,created,subject) VALUES(?,'open',?,?)",(u,now(),text[:80])).lastrowid
  else:
   r=c.execute('SELECT * FROM rls_tickets WHERE id=?',(i,)).fetchone()
   if not r or r['uid']!=u or r['status']!='open':raise Failure('تیکت باز یافت نشد.')
  c.execute('INSERT INTO rls_messages(ticket,uid,body,created) VALUES(?,?,?,?)',(i,actor or u,text,now()))
 return i
def campaign(s,body,target):
 if target not in ('all','buyers','nonbuyers','wallet'):raise Failure('گروه مخاطب نامعتبر.')
 body=str(body).strip()[:3900]
 if not body:raise Failure('متن پیام خالی است.')
 where={'all':'1=1','buyers':"EXISTS(SELECT 1 FROM orders WHERE uid=u.id AND kind='purchase' AND status='fulfilled')",'nonbuyers':"NOT EXISTS(SELECT 1 FROM orders WHERE uid=u.id AND kind='purchase' AND status='fulfilled')",'wallet':'EXISTS(SELECT 1 FROM rls_wallet WHERE uid=u.id AND balance>0)'}[target]
 with s.db() as c:
  c.execute('BEGIN IMMEDIATE')
  i=c.execute('INSERT INTO rls_campaigns(body,target,created) VALUES(?,?,?)',(body,target,now())).lastrowid
  c.execute(f"INSERT INTO rls_delivery SELECT ?,u.id,'queued' FROM users u WHERE u.blocked=0 AND {where}",(i,))
 return i
def tick(a):
 s=a.s
 # Claim before network call: ambiguous delivery is never resent automatically.
 for r in s.rows("SELECT d.campaign,d.uid,c.body FROM rls_delivery d JOIN rls_campaigns c ON c.id=d.campaign WHERE d.status='queued' ORDER BY d.campaign LIMIT 12"):
  with s.db() as c:
   if c.execute("UPDATE rls_delivery SET status='sending' WHERE campaign=? AND uid=? AND status='queued'",(r['campaign'],r['uid'])).rowcount!=1:continue
  result='sent'
  try:
   if s.isblocked(r['uid']):result='skipped'
   else:a.send(r['uid'],r['body'])
  except Exception:result='failed'
  with s.db() as c:c.execute('UPDATE rls_delivery SET status=? WHERE campaign=? AND uid=?',(result,r['campaign'],r['uid']))
 for o in s.rows("SELECT * FROM orders WHERE kind='purchase' AND status='fulfilled' AND expires>? AND expires<=?",(now(),now()+3*86400)):
  with s.db() as c:
   if c.execute('INSERT OR IGNORE INTO rls_reminders VALUES(?,?)',(o['id'],o['expires'])).rowcount!=1:continue
  try:a.send(o['uid'],msg(s,'reminder',id=o['id']))
  except Exception:s.event('error','ارسال یادآوری ناموفق #'+str(o['id']))
def backup(s):
 path=Path(s.path).parent/('rls-backup-'+str(now())+'-'+secrets.token_hex(4)+'.sqlite3')
 with s.db() as c,closing(sqlite3.connect(path)) as dst:c.backup(dst)
 path.chmod(0o600);return path
def restore(s,filename):
 # Offline only: rollback of financial history is hazardous; explicit operator confirmation required.
 if not re.fullmatch(r'rls-backup-[0-9]+-[a-f0-9]+\.sqlite3',filename):raise Failure('نام بکاپ معتبر نیست.')
 path=Path(s.path).parent/filename
 if not path.is_file() or path.is_symlink():raise Failure('فایل بکاپ پیدا نشد.')
 with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as src:
  if src.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise Failure('بکاپ خراب است.')
  tables={r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
  if not {'orders','users','settings','rls_ledger'}<=tables:raise Failure('بکاپ نسخه ۰.۲ معتبر نیست.')
  before=backup(s)
  with s.db() as dst:src.backup(dst)
 return before

def addon_quote(s,u,parent_id,operation,amount=0):
 """Main panel provides relative credit addition; renewal means refill + contractual reminder."""
 parent=s.find_order(parent_id);old=json.loads(parent['spec'])
 if parent['uid']!=u or parent['kind']!='purchase' or parent['status']!='fulfilled' or old.get('operation') or not parent['account']:raise Failure('پنل اصلی قابل دسترسی نیست.')
 if parent['account']!='rls'+str(parent['id'])+'u'+str(parent['uid'])[-8:]:raise Failure('این حساب نیازمند بررسی پشتیبانی است.')
 if old.get('gb',0)<=0 or not old.get('product_id'):raise Failure('برای این نوع پنل تمدید/حجم نیازمند بررسی پشتیبانی است.')
 import catalog
 prod=catalog.Catalog(s).product(old['product_id'])
 if not prod['active']:raise Failure('تعرفه محصول فعال نیست؛ با پشتیبانی هماهنگ کنید.')
 if operation=='volume':
  gb=n(amount,1,10**6); mode='gb'; price=prod['gb_rate']*gb
 elif operation=='renew':
  gb=n(old['gb'],1,10**6); mode=old.get('mode')
  if mode=='fixed':price=prod['fixed_price']
  elif mode=='gb':price=prod['gb_rate']*gb
  else:raise Failure('برای این نوع پنل نیاز به بررسی پشتیبانی است.')
 else:raise Failure('نوع عملیات نامعتبر.')
 price=n(price,1)
 return dict(name=('افزایش حجم' if operation=='volume' else 'تمدید اعتبار')+' · '+prod['name'],product_id=prod['id'],mode=mode,operation=operation,parent=parent_id,gb=gb,users=0,devices=0,days=0,inbounds=old.get('inbounds',[]),server_id=old.get('server_id',0),renew_days=prod.get('valid_days',0) if operation=='renew' else 0),price

def template(key,value):
 raw=str(value).strip()[:3000]
 if key=='receipt_caption' and len(raw)>750:raise Failure('متن زیر رسید حداکثر ۷۵۰ کاراکتر باشد.')
 if not raw:raw=TEXTS[key]
 required={'approved':('url','username','password'),'trial_ready':('url','username','password'),'config_ready':('url',),'pay_prompt':('id','price','card','holder'),'rejected':('id','reason'),'order_summary':('name','price'),'receipt_caption':('id','uid','price','status'),'addon_ok':('gb','username','id')}
 for field in required.get(key,()):
  if '{'+field+'}' not in raw:raise Failure('متغیر ضروری را حذف نکنید: '+field)
 return raw

TEXTS.update({
 'order_summary':'🧾 خلاصه سفارش\n\n{name}\nحجم: {gb}\nسقف کاربر: {users}\nمبلغ: {price} تومان',
 'receipt_caption':'🧾 رسید #{id}\nکاربر: {uid}\nمحصول: {name}\nمبلغ: {price} تومان\n{status}',
 'trial_processing':'🎁 تست #{id} در حال ساخت است.',
 'wallet_balance':'💳 کیف پول\nموجودی: {balance} تومان',
 'addon_ok':'✅ {gb} گیگ اعتبار به پنل {username} اضافه شد. سفارش #{id}.',
 'wallet_order':'پرداخت کیف پول سفارش #{id} انجام شد؛ در حال تحویل.',
})
TEXT_LABELS={'welcome':'پیام خوشامدگویی','home_hint':'راهنمای منوی اصلی','receipt_received':'دریافت رسید','approved':'تحویل پنل خرید','rejected':'رد رسید','trial_ready':'تحویل پنل تست','config_ready':'تحویل کانفیگ تست','trial_duration':'حجم و مدت تست','pay_prompt':'اطلاعات پرداخت کارت به کارت','topup_ok':'شارژ کیف پول','reminder':'یادآوری اعتبار','ticket_saved':'ثبت پیام پشتیبانی','support_intro':'شروع تیکت','order_summary':'خلاصه سفارش','receipt_caption':'متن زیر رسید مدیر','trial_processing':'در حال ساخت تست','wallet_balance':'موجودی کیف پول','addon_ok':'تحویل افزایش حجم','wallet_order':'پرداخت کیف پول'}
