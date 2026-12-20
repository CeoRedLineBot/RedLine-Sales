"""Independent product catalogue. No default/global inbound fallback."""
import json, re, secrets, time, html
from panel_adapter import Failure, numeric
import sales_plus, receipt_plus, store_tools

FEATURES={
 'buy':('🛒 خرید پنل','success'), 'trial':('🎁 دریافت تست','success'),
 'panels':('🗂 پنل‌های من','primary'), 'orders':('📋 سفارش‌های من','primary'),
 'guide':('📘 راهنمای اتصال','primary'), 'support':('💬 پشتیبانی','danger'),
 'account':('👤 حساب کاربری','primary'), 'invite':('🎁 دعوت دوستان','primary'), 'wallet':('💳 کیف پول','success')}
DEFAULT_MENU={k:{'enabled':True,'label':v[0],'style':v[1]} for k,v in FEATURES.items()}
FIELDS={'fixed_price':('قیمت ثابت (تومان)',0,10**12), 'fixed_gb':('حجم ثابت (گیگ)',0,10**6), 'fixed_users':('سقف کاربران خرید ثابت',0,10**6), 'gb_rate':('قیمت هر گیگ (اعتبار پیش‌پرداخت)',0,10**9), 'gb_min':('حداقل گیگ',1,10**6), 'gb_users':('سقف کاربران خرید حجمی',0,10**6), 'user_rate':('قیمت هر کاربر (نامحدود حجمی)',0,10**9), 'user_min':('حداقل تعداد کاربر',1,10**6), 'devices':('سقف دستگاه',0,10000), 'days':('سقف مدت کاربر (روز)',0,3650), 'trial_gb':('حجم تست',0,10**6), 'trial_users':('سقف کاربران تست',0,10**6), 'trial_hours':('مدت تست (ساعت)',1,168),'stock':('موجودی کل فروش (۰ نامحدود)',0,10**6),'valid_days':('مدت قراردادی برای یادآوری (روز، ۰ خاموش)',0,3650)}
DEFAULT_PRODUCT=dict(fixed_price=0,fixed_gb=0,fixed_users=0,gb_rate=0,gb_min=10,gb_users=0,user_rate=0,user_min=1,devices=2,days=30,trial_gb=5,trial_users=3,trial_hours=24,stock=0,valid_days=0,server_id=0,trial_enabled=False,config_trial_enabled=False,active=False,payg=False,description='',inbounds=[])
def num(v,lo=0,hi=10**12): return int(numeric(str(v),lo,hi))
def name(v,limit=60):
 v=str(v).strip()
 if not v or len(v)>limit or any(ord(x)<32 for x in v): raise Failure('نام را کوتاه و بدون خط جدید وارد کنید.')
 return v
def flag(v): return v if isinstance(v,bool) else ({'true':True,'false':False}[v.lower()] if isinstance(v,str) and v.lower() in ('true','false') else bool(num(v,0,1)))
def menu(s):
 saved=s.get('catalog_menu') or {}
 return {k:{**v,**saved.get(k,{})} for k,v in DEFAULT_MENU.items()}
def enabled(s,k): return menu(s)[k]['enabled']
def require(s,k):
 if not enabled(s,k): raise Failure('این بخش در حال حاضر غیرفعال است.')
def trial_scope(db,spec):
 mode='config' if spec.get('mode')=='config_trial' else 'panel'
 if spec.get('trial_scope'):
  return spec['trial_scope']
 if not spec.get('product_id'):
  return mode+':legacy'
 category=db.execute('SELECT id FROM categories WHERE name=?',(spec.get('category'),)).fetchone()
 if not category:
  category=db.execute('SELECT category FROM products WHERE id=?',(spec['product_id'],)).fetchone()
 return f'{mode}:{category[0]}' if category else f'{mode}:product:{spec["product_id"]}'
class Catalog:
 def __init__(self,s): self.s=s
 @staticmethod
 def schema(c):
  c.executescript('''CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY,name TEXT UNIQUE NOT NULL,active INTEGER NOT NULL DEFAULT 1);
 CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY,category INTEGER NOT NULL,name TEXT NOT NULL,data TEXT NOT NULL, UNIQUE(category,name));
 CREATE TABLE IF NOT EXISTS referrals(uid INTEGER PRIMARY KEY,referrer INTEGER NOT NULL,created INTEGER NOT NULL);
 CREATE TABLE IF NOT EXISTS catalog_seen(uid INTEGER PRIMARY KEY);''')
  c.execute('BEGIN IMMEDIATE')
  for table,column,declaration in (('categories','parent_id','INTEGER'),('categories','archived','INTEGER NOT NULL DEFAULT 0'),('products','archived','INTEGER NOT NULL DEFAULT 0')):
   if column not in {r[1] for r in c.execute(f'PRAGMA table_info({table})')}:
    c.execute(f'ALTER TABLE {table} ADD COLUMN {column} {declaration}')
 def categories(self,visible=False,archived=False):
  return self.s.rows('SELECT c.* FROM categories c LEFT JOIN categories parent ON parent.id=c.parent_id WHERE c.archived=? '+('AND c.active=1 AND coalesce(parent.active,1)=1 AND coalesce(parent.archived,0)=0 ' if visible else '')+'ORDER BY c.id',(int(archived),))
 def category(self,i,include_archived=False):
  r=self.s.rows('SELECT * FROM categories WHERE id=? AND (archived=0 OR ?)',(num(i,1),include_archived))
  if not r: raise Failure('دسته پیدا نشد.')
  return r[0]
 def save_category(self,title,active,i=0,parent=None):
  title=name(title); active=int(flag(active)); i=num(i)
  with self.s.db() as c:
   c.execute('BEGIN IMMEDIATE')
   if parent is None and i:
    current=c.execute('SELECT parent_id FROM categories WHERE id=? AND archived=0',(i,)).fetchone()
    if not current: raise Failure('دسته پیدا نشد.')
    parent=current[0]
   parent=num(parent or 0) or None
   if parent and (parent==i or not c.execute('SELECT 1 FROM categories WHERE id=? AND parent_id IS NULL AND archived=0',(parent,)).fetchone()):
    raise Failure('دستهٔ بالادست باید یک دستهٔ اصلی باشد.')
   if i and parent and c.execute('SELECT 1 FROM categories WHERE parent_id=?',(i,)).fetchone():
    raise Failure('ابتدا زیردسته‌های این دسته را جابه‌جا کنید.')
   if i:
    if c.execute('UPDATE categories SET name=?,active=?,parent_id=? WHERE id=? AND archived=0',(title,active,parent,i)).rowcount!=1: raise Failure('دسته پیدا نشد.')
    return i
   return c.execute('INSERT INTO categories(name,active,parent_id) VALUES(?,?,?)',(title,active,parent)).lastrowid
 def products(self,cat=None,visible=False,archived=False,include_archived=False):
  sql='''SELECT p.*,c.name category_name,c.active category_active,c.parent_id,c.archived category_archived,
   coalesce(parent.active,1) parent_active,coalesce(parent.archived,0) parent_archived
   FROM products p JOIN categories c ON c.id=p.category
   LEFT JOIN categories parent ON parent.id=c.parent_id WHERE (p.archived=? OR ?)'''; args=(int(archived),include_archived)
  if cat is not None: sql+=' AND p.category=?'; args+=(num(cat,1),)
  rows=[{**DEFAULT_PRODUCT,**json.loads(r['data']),**r} for r in self.s.rows(sql+' ORDER BY p.id',args)]
  return [r for r in rows if r['active'] and r['category_active'] and r['parent_active'] and not (r['archived'] or r['category_archived'] or r['parent_archived'])] if visible else rows
 def product(self,i,visible=False,include_archived=False):
  i=num(i,1); rows=[r for r in self.products(visible=visible,include_archived=include_archived) if r['id']==i]
  if not rows: raise Failure('محصول در دسترس نیست.')
  return rows[0]
 def set_archived(self,kind,i,value):
  table={'category':'categories','product':'products'}[kind]
  with self.s.db() as c:
   if c.execute(f'UPDATE {table} SET archived=? WHERE id=?',(int(value),num(i,1))).rowcount!=1: raise Failure('مورد پیدا نشد.')
 def save_product(self,category,title,data,allowed,i=0):
  category=self.category(category)['id']; title=name(title); i=num(i)
  # Optional limits: blank or zero maps to no cap. Empty duration defaults to 24h.
  data=dict(data)
  for k in ('devices','trial_gb','trial_users'):
   if k in data and not str(data[k]).strip(): data[k]=0
  if 'trial_hours' in data and str(data['trial_hours']).strip() in ('','0'): data['trial_hours']=24
  out={k:num(data.get(k,DEFAULT_PRODUCT[k]),lo,hi) for k,(_,lo,hi) in FIELDS.items()}
  out['server_id']=num(data.get('server_id',0),0,10**9); sales_plus.server(self.s,out['server_id'])
  out.update(active=flag(data.get('active',0)),payg=flag(data.get('payg',0)),trial_enabled=flag(data.get('trial_enabled',0)),config_trial_enabled=flag(data.get('config_trial_enabled',0)),description=str(data.get('description','')).strip()[:1000])
  ids=list(dict.fromkeys(str(num(v,1,10**9)) for v in data.get('inbounds',[])))
  if len(ids)>200 or not set(ids)<=set(allowed): raise Failure('کانفیگ نامعتبر است؛ اتصال پنل و انتخاب‌ها را بررسی کنید.')
  out['inbounds']=ids
  if out['fixed_price'] and not (out['fixed_gb'] or out['fixed_users']): raise Failure('برای خرید ثابت، حجم یا تعداد کاربر را تعیین کنید.')
  # Trial volume and user caps may both be zero; expiration remains mandatory.
  if out['active'] and (not ids or not any(out[k] for k in ('fixed_price','gb_rate','user_rate','trial_enabled','config_trial_enabled'))): raise Failure('محصول فعال نیاز به کانفیگ اختصاصی و حداقل یک نوع خرید یا تست دارد.')
  with self.s.db() as c:
   c.execute('BEGIN IMMEDIATE')
   if not c.execute('SELECT 1 FROM categories WHERE id=? AND archived=0',(category,)).fetchone(): raise Failure('دسته در دسترس نیست.')
   if i:
    if c.execute('UPDATE products SET category=?,name=?,data=? WHERE id=? AND archived=0',(category,title,json.dumps(out,ensure_ascii=False),i)).rowcount!=1: raise Failure('محصول پیدا نشد.')
    return i
   return c.execute('INSERT INTO products(category,name,data) VALUES(?,?,?)',(category,title,json.dumps(out,ensure_ascii=False))).lastrowid
 def toggle_product(self,i):
  p=self.product(i); p['active']=False
  with self.s.db() as c: c.execute('UPDATE products SET data=? WHERE id=?',(json.dumps({k:p[k] for k in DEFAULT_PRODUCT},ensure_ascii=False),p['id']))
 def quote(self,i,mode,amount=0):
  p=self.product(i,True); spec=dict(name=p['name'],product_id=p['id'],category=p['category_name'],mode=mode,devices=p['devices'],days=p['days'],inbounds=p['inbounds'],server_id=p['server_id'],stock=p['stock'],valid_days=p['valid_days'])
  store_tools.check_sale(self.s,p['server_id'],mode)
  if not spec['inbounds']: raise Failure('کانفیگ محصول تنظیم نشده.')
  if mode=='fixed' and p['fixed_price']: spec.update(gb=p['fixed_gb'],users=p['fixed_users']); price=p['fixed_price']
  elif mode=='gb' and p['gb_rate']:
   n=num(amount,p['gb_min'],10**6); spec.update(gb=n,users=p['gb_users']); price=n*p['gb_rate']
   if store_tools.is_payg(p):store_tools.check_payg(self.s,price)
  elif mode=='user' and p['user_rate']:
   n=num(amount,p['user_min'],10**6); spec.update(gb=0,users=n); price=n*p['user_rate']
  elif mode=='trial' and p['trial_enabled']:
   spec.update(gb=p['trial_gb'],users=p['trial_users'],hours=p['trial_hours'] or 24); price=0
   if self.s.get('auto_trials'): spec['days']=max(1,(spec['hours']+23)//24)
  elif mode=='config_trial' and p['config_trial_enabled'] and self.s.get('config_trial_enabled') and self.s.get('auto_trials'):
   spec.update(gb=self.s.get('config_trialgb'),users=1,hours=self.s.get('config_trialdays')*24,days=self.s.get('config_trialdays')); price=0
  else: raise Failure('نوع خرید یا تست فعال نیست.')
  if price>10**12: raise Failure('مبلغ خارج از محدوده است.')
  return spec,price

def button(text,action,style='primary'):
 b={'text':text,'callback_data':action}
 if style in ('primary','success','danger'): b['style']=style
 return b

def inline(a,u,text,rows,rich=False):
 opts={'chat_id':u,'text':text,'reply_markup':{'inline_keyboard':rows}}
 if rich: opts['parse_mode']='HTML'
 context=getattr(a,'_catalog_edit',None)
 if context and context[0]==u:
  try: a.t.call('editMessageText',message_id=context[1],**opts); return
  except Failure as err:
   message=str(err).lower()
   if 'message is not modified' in message: return
   if not message.startswith('telegram http 400:') or not any(reason in message for reason in (
    'message to edit not found',"message can't be edited",'message is too old','there is no text in the message to edit'
   )): raise
 a.t.call('sendMessage',**opts)
def home(a,u,preview=False):
 m=menu(a.s); rows=[]; emojis=a.s.get('rls_emojis') or {}
 if not sales_plus.role(a,u) and not preview and a.s.get('channel'):
  try:a.membership(u)
  except Failure:
   channel=a.s.get('channel'); inline(a,u,'برای استفاده از فروشگاه ابتدا عضو کانال شوید.',[[{'text':'عضویت در کانال','url':'https://t.me/'+channel[1:]}],[button('عضو شدم','c:home')]]);return
 for keys in (a.s.get('rls_layout_draft') or sales_plus.layouts(a.s,FEATURES)) if preview else sales_plus.layouts(a.s,FEATURES):
  row=[]
  for k in keys:
   if not m[k]['enabled'] or (k=='trial' and not (a.s.get('auto_trials') and (a.s.get('trial_enabled') or a.s.get('config_trial_enabled')))):continue
   b=button(m[k]['label'],'c:'+k,m[k]['style'])
   if emojis.get(k):b['icon_custom_emoji_id']=emojis[k]
   row.append(b)
  if row:rows.append(row)
 if sales_plus.role(a,u) and not preview:rows.append([button('⚙️ مدیریت فروش','p:admin')])
 brand=html.escape(a.s.get('store_brand') or 'RedLine Sales'); welcome=html.escape(a.s.get('welcome') or '')
 hint=html.escape(sales_plus.msg(a.s,'home_hint'))
 if preview:
  # Non-interactive labels: preview never executes a real customer action.
  return a.t.call('sendMessage',chat_id=u,text='👁 پیش‌نمایش\n'+brand+'\n'+welcome+'\n'+hint+'\n'+'\n'.join('  |  '.join(b['text'] for b in row) for row in rows))
 if a.s.get('rls_banner') and not getattr(a,'_catalog_edit',None):
  try:a.t.call('sendPhoto',chat_id=u,photo=a.s.get('rls_banner'))
  except Failure:pass
 inline(a,u,f'<b>🔴 {brand}</b>\n━━━━━━━━━━━━━━━━━━\n{welcome}\n\n{hint}\n━━━━━━━━━━━━━━━━━━\n<b>{brand} | فروشگاه نمایندگی</b>',rows,rich=True)
def back(): return [button('🏠 منوی اصلی','c:home')]
def modes(p,trial,s,cfg=None):
 cfg=cfg or store_tools.settings(s)
 if cfg['pause'] or store_tools.server_paused(cfg,p['server_id']): return False
 if trial:return ((p['trial_enabled'] and s.get('trial_enabled')) or (p['config_trial_enabled'] and s.get('config_trial_enabled')))
 return bool(p['fixed_price'] or p['user_rate'] or (p['gb_rate'] and (not p['payg'] or cfg['payg'])))
def categories(a,u,trial=False):
 require(a.s,'trial' if trial else 'buy'); a.states.pop(u,None)
 if trial and not (a.s.get('auto_trials') and (a.s.get('trial_enabled') or a.s.get('config_trial_enabled'))): raise Failure('تست غیرفعال است.')
 cfg=store_tools.settings(a.s)
 if cfg['pause']: raise Failure(cfg['pause_message'])
 c=Catalog(a.s); active={p['category'] for p in c.products(visible=True) if modes(p,trial,a.s,cfg)}
 cats=c.categories(True); parents={x['parent_id'] for x in cats if x['id'] in active}
 rows=[[button(x['name'],f'c:cat:{x["id"]}:{int(trial)}')] for x in cats
       if (cfg['subcategories'] and not x['parent_id'] and (x['id'] in active or x['id'] in parents))
       or (not cfg['subcategories'] and x['id'] in active)]
 inline(a,u,('🎁 دریافت پنل تست' if trial else '🛒 خرید پنل')+'\n\n'+('دسته‌بندی مورد نظر را انتخاب کنید.' if rows else 'در حال حاضر محصول فعالی موجود نیست.'),rows+[back()])
def product_view(a,u,i,trial=False):
 require(a.s,'trial' if trial else 'buy'); p=Catalog(a.s).product(i,True); rows=[]
 cfg=store_tools.settings(a.s)
 store_tools.check_sale(a.s,p['server_id'],'trial' if trial else 'fixed')
 if trial and p['trial_enabled'] and a.s.get('trial_enabled') and a.s.get('auto_trials'): rows.append([button('🎁 دریافت پنل تست',f'c:mode:{i}:trial','success')])
 if trial and p['config_trial_enabled'] and a.s.get('config_trial_enabled') and a.s.get('auto_trials'): rows.append([button('🔗 دریافت کانفیگ تست',f'c:mode:{i}:config_trial','success')])
 if not trial:
  for key,mode,label in [('fixed_price','fixed','📦 خرید حجم / تعداد ثابت'),('gb_rate','gb','📊 خرید اعتبار حجمی'),('user_rate','user','👥 خرید بر اساس تعداد کاربر')]:
   if mode=='gb' and p['payg']:
    if not cfg['payg']:continue
    label='خرید اعتبار | Pay As You Go'
   if p[key]: rows.append([button(label,f'c:mode:{i}:{mode}','success' if mode!='fixed' else 'primary')])
 if not rows: raise Failure('خرید یا تست این محصول در دسترس نیست.')
 txt=p['name']+'\n\n'+p['description']+'\n'+('\nقیمت هر گیگ: {:,} تومان'.format(p['gb_rate']) if p['gb_rate'] and not trial else '')+('\nقیمت هر کاربر: {:,} تومان'.format(p['user_rate']) if p['user_rate'] and not trial else '')+('\nقیمت ثابت: {:,} تومان'.format(p['fixed_price']) if p['fixed_price'] and not trial else '')
 if not trial and p.get('stock'):
  with a.s.db() as db:
   try:sales_plus.stock(db,{'product_id':p['id'],'stock':p['stock']})
   except Failure:rows=[];txt+='\n⛔ موجودی تمام شده.'
 if trial and p['trial_enabled'] and a.s.get('trial_enabled'): txt+=f'\nپنل تست: {p["trial_gb"]} گیگ | {p["trial_hours"]} ساعت'
 if trial and p['config_trial_enabled'] and a.s.get('config_trial_enabled'): txt+=f'\nکانفیگ تست: {a.s.get("config_trialgb")} گیگ | {a.s.get("config_trialdays")} روز'
 inline(a,u,txt,rows+[[button('↩ بازگشت',f'c:cat:{p["category"]}:{int(trial)}')],back()])
def show_quote(a,u,i,mode,n=0):
 c=Catalog(a.s); spec,price=c.quote(i,mode,n); nonce=secrets.token_hex(6)
 trial=mode in ('trial','config_trial')
 final,base,coupon=(0,0,'') if trial else sales_plus.quote_preview(a.s,u,spec,price)
 if mode=='gb' and c.product(i).get('payg'):store_tools.check_payg(a.s,final)
 a.states[u]=('catalog_quote',i,mode,n,spec,price,nonce,time.monotonic()+900,final)
 txt=sales_plus.msg(a.s,'order_summary',name=spec['name'],gb=spec['gb'] or 'نامحدود',users=spec['users'] or 'بدون سقف',price=f'{final:,}')
 if base>final:txt+=f'\nتخفیف: {base-final:,} تومان'
 rows=[[button('✅ ثبت درخواست' if trial else '✅ پرداخت کارت به کارت','c:confirm:'+nonce,'success')]] if trial or a.s.get('card') else []
 if not trial:
  if enabled(a.s,'wallet') and a.s.get('live_provision') and sales_plus.funds(a.s,u)>=final:rows.append([button('💳 پرداخت از کیف پول','c:walletpay:'+nonce,'success')])
  rows.append([button('🏷 اعمال کد تخفیف','p:coupon')])
 rows += [[button('↩ بازگشت',f'c:product:{i}:{int(trial)}')],back()]
 inline(a,u,txt,rows)
def admin_home(a,u):
 if u not in a.admins: raise Failure('دسترسی ندارید.')
 inline(a,u,'🔴 مدیریت فروشگاه\n\nدسته، محصول، قیمت و کانفیگ را از همین منو مدیریت کنید. تنظیمات کامل‌تر در وب‌پنل نیز در دسترس است.',[[button('📁 دسته‌بندی‌ها','c:acats'),button('📦 محصولات','c:aprods')],[button('➕ دسته جدید','c:acreate','success'),button('👁 امکانات منو','c:afeatures')],[button('📊 آمار فروش','c:astats'),button('🧾 سفارش‌های باز','c:aorders')],[button('📣 گزارش‌ها','c:areports'),button('🎁 تنظیم تست','c:atrial')],[button('امکانات فروشگاه','c:aoptions')],back()])
def callback(a,u,data):
 if not isinstance(data,str) or not data.startswith('c:'): return
 parts=data.split(':'); op=parts[1]; s=a.s; c=Catalog(s)
 if op=='home': a.states.pop(u,None); home(a,u); return
 if op in ('buy','trial'): categories(a,u,op=='trial'); return
 if op=='cat':
  trial=flag(parts[3]); require(s,'trial' if trial else 'buy'); a.states.pop(u,None)
  cat_id=num(parts[2],1); cfg=store_tools.settings(s)
  if cfg['pause']: raise Failure(cfg['pause_message'])
  cats=c.categories(True)
  cat=next((x for x in cats if x['id']==cat_id),None)
  if cat is None:
   categories(a,u,trial); return
  products=[p for p in c.products(visible=True) if modes(p,trial,s,cfg)]
  active={p['category'] for p in products}
  rows=[[button(x['name'],f'c:cat:{x["id"]}:{int(trial)}')] for x in cats if cfg['subcategories'] and x['parent_id']==cat['id'] and x['id'] in active]
  rows += [[button(p['name'],f'c:product:{p["id"]}:{int(trial)}')] for p in products if p['category']==cat['id']]
  previous=f'c:cat:{cat["parent_id"]}:{int(trial)}' if cfg['subcategories'] and cat['parent_id'] else 'c:trial' if trial else 'c:buy'
  inline(a,u,cat['name']+'\n'+('زیردسته یا تعرفه را انتخاب کنید.' if rows else 'تعرفه‌ای در دسترس نیست.'),rows+[[button('↩ بازگشت',previous)],back()]); return
 if op=='product': a.states.pop(u,None); product_view(a,u,parts[2],flag(parts[3])); return
 if op=='mode':
  i=num(parts[2],1); mode=parts[3]; require(s,'trial' if mode in ('trial','config_trial') else 'buy'); a.membership(u)
  if mode in ('trial','config_trial') and not (s.get('auto_trials') and s.get('config_trial_enabled' if mode=='config_trial' else 'trial_enabled')): raise Failure('تست غیرفعال است.')
  if mode not in ('trial','config_trial') and not s.get('card') and not sales_plus.funds(s,u): raise Failure('پرداخت تنظیم نشده است.')
  if mode in ('gb','user'):
   p=c.product(i,True); rate=p['gb_rate' if mode=='gb' else 'user_rate']; minimum=p['gb_min' if mode=='gb' else 'user_min']
   store_tools.check_sale(s,p['server_id'],mode)
   if not rate: raise Failure('این نوع خرید غیرفعال است.')
   cfg=store_tools.settings(s)
   if mode=='gb' and p['payg']:
    if not cfg['payg']: raise Failure('خرید اعتبار خاموش است.')
    minimum=max(minimum,(cfg['payg_min']+rate-1)//rate)
   a.states[u]=('catalog_amount',i,mode,time.monotonic()+900); inline(a,u,f'مقدار مورد نظر را به عدد بفرستید. حداقل {minimum:,}؛ قیمت واحد {rate:,} تومان.',[back()]); return
  show_quote(a,u,i,mode); return
 if op in ('confirm','walletpay'):
  st=a.states.get(u)
  if not st or st[0]!='catalog_quote' or st[6]!=parts[2] or st[7]<time.monotonic(): raise Failure('این پیش‌فاکتور منقضی شده. دوباره انتخاب کنید.')
  _,i,mode,n,old,oldprice,_,_,final=st; require(s,'trial' if mode in ('trial','config_trial') else 'buy'); a.membership(u)
  new,price=c.quote(i,mode,n)
  if new!=old or price!=oldprice: a.states.pop(u,None); raise Failure('قیمت یا مشخصات تغییر کرده؛ دوباره انتخاب کنید.')
  if mode not in ('trial','config_trial') and not s.get('card') and not sales_plus.funds(s,u): raise Failure('پرداخت تنظیم نشده است.')
  wallet=(op=='walletpay')
  if wallet:require(s,'wallet')
  elif mode not in ('trial','config_trial') and not s.get('card'):raise Failure('پرداخت کارت به کارت تنظیم نشده.')
  if wallet and mode in ('trial','config_trial'):raise Failure('نوع پرداخت نامعتبر.')
  oid=s.order(u,'trial' if mode in ('trial','config_trial') else 'purchase',new,price,wallet=wallet,expected=final); a.states.pop(u,None)
  if mode in ('trial','config_trial'):
   inline(a,u,sales_plus.msg(s,'trial_processing',id=oid),[back()])
  elif wallet:
   inline(a,u,sales_plus.msg(s,'wallet_order',id=oid),[back()])
  else: a.order_prompt(u,oid)
  return
 if op=='wallet':require(s,'wallet');receipt_plus.customer_wallet(a,u);return
 if op in ('panels','orders','account','guide','support','invite'):
  require(s,op); a.states.pop(u,None)
  if op=='panels':
   items=[o for o in s.rows("SELECT * FROM orders WHERE uid=? AND kind='purchase' AND status='fulfilled' ORDER BY id DESC LIMIT 100",(u,)) if not json.loads(o['spec']).get('operation')][:20]
   txt='🗂 پنل‌های من\n'+('\n'.join(f'{o["account"]} | سفارش #{o["id"]}'+(' | اعتبار قراردادی تا '+time.strftime('%Y-%m-%d',time.localtime(o['expires'])) if o['expires'] else '') for o in items) or 'هنوز پنلی ثبت نشده است.')
   extra=store_tools.on(s,'redelivery')
   inline(a,u,txt,[[button(f'تمدید #{o["id"]}',f'p:service:{o["id"]}:renew'),button('افزایش حجم',f'p:service:{o["id"]}:volume')]+([button('اطلاعات ورود',f'p:delivery:{o["id"]}')] if extra else []) for o in items]+[back()]);return
  elif op=='orders':
   names={'awaiting_receipt':'منتظر رسید','pending':'منتظر تأیید','review':'بررسی دستی','provisioning':'در حال ساخت','fulfilled':'تحویل شده','rejected':'رد شده','expired':'منقضی'}; orders=s.rows('SELECT * FROM orders WHERE uid=? ORDER BY id DESC LIMIT 15',(u,)); txt='📋 سفارش‌های من\n'+('\n'.join(f'#{o["id"]} | {names.get(o["status"],o["status"])} | {o["price"]:,} تومان' for o in orders) or 'سفارشی وجود ندارد.')
   rows=[[button(f'ارسال رسید #{o["id"]}',f'c:receipt:{o["id"]}'),button('لغو',f'p:cancelorder:{o["id"]}','danger')] for o in orders if o['status']=='awaiting_receipt']; inline(a,u,txt,rows+[back()]); return
  elif op=='account': txt=f'👤 حساب کاربری\nشناسه: {u}\nتعداد سفارش‌ها: '+str(len(s.rows('SELECT id FROM orders WHERE uid=?',(u,))))
  elif op=='invite':
   username=a.t.call('getMe')['username']; txt=f'🎁 دعوت دوستان\nلینک معرفی شما:\nhttps://t.me/{username}?start=ref_{u}\nپورسانت خرید موفق: {s.get("referral_percent") or 0}٪'
  elif op=='guide': txt=s.get('catalog_guide') or 'محصول را انتخاب کنید، قیمت را تأیید کنید و رسید را ارسال کنید. برای دریافت راهنمای اتصال با پشتیبانی تماس بگیرید.'
  else:
   store_tools.support_menu(a,u); return
  inline(a,u,txt,[back()]); return
 if op=='receipt':
  o=s.find_order(num(parts[2],1));
  if o['uid']!=u or o['status']!='awaiting_receipt': raise Failure('سفارش قابل دسترسی نیست.')
  a.order_prompt(u,o['id']); return
 if u not in a.admins: raise Failure('دسترسی ندارید.')
 if op=='admin': a.states.pop(u,None); admin_home(a,u); return
 if op=='aoswitch':
  store_tools.switch_feature(s,parts[2],parts[3]); callback(a,u,'c:aoptions'); return
 if op=='spam_exempt':
  duration=num(parts[2],0,24)
  if duration not in (0,1,24):raise Failure('مدت معافیت نامعتبر است.')
  a.states[u]=('spam_exempt',duration,time.monotonic()+300)
  inline(a,u,'آیدی عددی کاربر یا یکی از پیام‌های قابل‌فورواردش را بفرست.',[[button('لغو','c:aoptions')]]); return
 if op=='spam_remove':
  store_tools.exemption(s,parts[2],0,remove=True);callback(a,u,'c:aoptions');return
 if op=='aoptions':
  a.states.pop(u,None)
  cfg=store_tools.settings(s)
  rows=[[button(('✅ ' if cfg[key] else '⏸ ')+label,f'c:aoswitch:{key}:{int(not cfg[key])}')] for key,(label,_) in store_tools.FEATURES.items()]
  rows += [[button('معافیت ۱ ساعت','c:spam_exempt:1'),button('۲۴ ساعت','c:spam_exempt:24'),button('دائمی','c:spam_exempt:0')]]
  rows += [[button(f'لغو معافیت {x["uid"]}',f'c:spam_remove:{x["uid"]}')] for x in s.rows('SELECT uid FROM rls_spam_exempt WHERE expires=0 OR expires>? ORDER BY uid LIMIT 20',(int(time.time()),))]
  inline(a,u,'امکانات فروشگاه\nبرای تغییر وضعیت روی گزینه بزنید. تنظیم اعداد، ورود تعرفه و فهرست کامل معافیت‌ها در وب‌پنل مالک است.',rows+[[button('بازگشت','c:admin')]]); return
 if op in ('archive','archive_yes','unarchive','archive_list'):
  if not store_tools.on(s,'archive'):raise Failure('بایگانی خاموش است.')
  kind=parts[2]
  if kind not in ('category','product'):raise Failure('نوع نامعتبر است.')
  parent='c:acats' if kind=='category' else 'c:aprods'
  if op=='archive_list':
   rows=c.categories(archived=True) if kind=='category' else c.products(archived=True)
   inline(a,u,'موارد بایگانی‌شده',[[button('بازیابی '+x['name'],f'c:unarchive:{kind}:{x["id"]}','success')] for x in rows[:50]]+[[button('بازگشت',parent)]]);return
  i=num(parts[3],1)
  if op=='archive':
   row=c.category(i) if kind=='category' else c.product(i)
   inline(a,u,'حذف از فروشگاه و انتقال به بایگانی: '+row['name'],[[button('تأیید حذف',f'c:archive_yes:{kind}:{i}','danger')],[button('لغو',parent)]]);return
  c.set_archived(kind,i,op=='archive_yes'); callback(a,u,parent);return
 if op=='acats':
  browse=store_tools.on(s,'archive')
  rows=[[button(('✅ ' if x['active'] else '⏸ ')+x['name'],f'c:atcat:{x["id"]}')]+([button('حذف',f'c:archive:category:{x["id"]}','danger')] if browse else []) for x in c.categories()][:50]
  if browse:rows.append([button('بایگانی دسته‌ها','c:archive_list:category')])
  inline(a,u,'دسته‌ها — برای تغییر وضعیت انتخاب کنید.',rows+[[button('➕ دسته جدید','c:acreate','success'),button('بازگشت','c:admin')]]); return
 if op=='atcat':
  x=c.category(parts[2]); c.save_category(x['name'],1-x['active'],x['id']); callback(a,u,'c:acats'); return
 if op=='acreate': a.states[u]=('catalog_category',time.monotonic()+900); inline(a,u,'نام دسته جدید را وارد کنید.',[[button('لغو','c:admin','danger')]]); return
 if op=='aprods':
  rows=[[button(('✅ ' if p['active'] else '⏸ ')+p['name'],f'c:apedit:{p["id"]}')] for p in c.products()][:50]
  if store_tools.on(s,'archive'):rows.append([button('بایگانی محصولات','c:archive_list:product')])
  inline(a,u,'📦 محصولات — برای مدیریت انتخاب کنید.',rows+[[button('➕ محصول جدید','c:apnew','success')],[button('بازگشت','c:admin')]]); return
 if op.startswith('ap') or op=='atprod': admin_product(a,u,parts); return
 if op=='afeatures': inline(a,u,'نمایش امکانات منو — برای تغییر وضعیت لمس کنید.',[[button(('✅ ' if v['enabled'] else '⏸ ')+v['label'],f'c:af:{k}')] for k,v in menu(s).items()]+[[button('بازگشت','c:admin')]]); return
 if op=='af':
  k=parts[2]; m=menu(s)
  if k not in m: raise Failure('گزینه نامعتبر.')
  m[k]['enabled']=not m[k]['enabled']; s.set('catalog_menu',m); callback(a,u,'c:afeatures'); return
 if op=='atrial':
  a.states.pop(u,None)
  inline(a,u,'🎁 مدیریت سهمیه و تست\n\nسهمیه هر دسته جداست. مالک و مدیران دارای نقش سهمیه نامحدود دارند.',[[button('پنل تست: '+('فعال' if s.get('trial_enabled') else 'خاموش'),'c:atoggletrial:trial_enabled')],[button('کانفیگ تست: '+('فعال' if s.get('config_trial_enabled') else 'خاموش'),'c:atoggletrial:config_trial_enabled')],[button('سهمیه پنل: '+str(s.get('trialmax')),'c:atrialquota:trialmax'),button('سهمیه کانفیگ: '+str(s.get('config_trialmax')),'c:atrialquota:config_trialmax')],[button('ریست تست یک کاربر','c:aresetone','danger'),button('ریست همه','c:aresetall','danger')],[button('بازگشت','c:admin')]]); return
 if op=='atoggletrial':
  k=parts[2]
  if k not in ('trial_enabled','config_trial_enabled'): raise Failure('گزینه نامعتبر.')
  if k=='config_trial_enabled' and not s.get(k) and not s.get('auto_trials'): raise Failure('ابتدا ساخت خودکار را از وب فعال کنید.')
  s.set(k,not s.get(k)); callback(a,u,'c:atrial'); return
 if op=='atrialquota':
  k=parts[2]
  if k not in ('trialmax','config_trialmax'): raise Failure('گزینه نامعتبر.')
  a.states[u]=('trial_quota',k,time.monotonic()+900); inline(a,u,'سهمیه جدید را به عدد بفرستید.',[[button('لغو','c:atrial')]]); return
 if op=='aresetone': a.states[u]=('trial_reset_one',time.monotonic()+900); inline(a,u,'شناسه عددی کاربر را ارسال کنید.',[[button('لغو','c:atrial')]]); return
 if op=='aresetoneconfirm':
  st=a.states.get(u)
  if not st or st[0]!='trial_reset_one_confirm' or st[-1]<time.monotonic() or st[2]!=parts[2]:raise Failure('زمان یا شناسهٔ تأیید ریست معتبر نیست.')
  a.states.pop(u,None);s.reset_trials(st[1])
  inline(a,u,'سهمیه تست این کاربر ریست شد.',[[button('بازگشت','c:atrial')]]);return
 if op=='aresetall':
  a.states[u]=('trial_reset_all',time.monotonic()+120); inline(a,u,'دریافت تست جدید برای همه کاربران مجاز شود؟ تست‌های قبلی و سوابق باقی می‌مانند.',[[button('تأیید ریست همه','c:aresetconfirm','danger'),button('لغو','c:atrial')]]); return
 if op=='aresetconfirm':
  st=a.states.pop(u,None)
  if not st or st[0]!='trial_reset_all' or st[1]<time.monotonic(): raise Failure('زمان تأیید تمام شد.')
  s.reset_trials(); inline(a,u,'✅ سهمیه همه کاربران ریست شد؛ دریافت تست جدید مجاز است.',[[button('بازگشت','c:atrial')]]); return

 if op=='astats': inline(a,u,'📊 '+str(s.stats()),[[button('بازگشت','c:admin')]]); return
 if op=='aorders': receipt_plus.queue(a,u); return
 if op=='areports': a.dispatch(u,'📣 گزارش‌ها'); return
 raise Failure('گزینه نامعتبر.')
def text(a,u,t,photo):
 if photo: return False
 if t=='/start' or t.startswith('/start ') or t in ('/cancel','🏠 فروشگاه'):
  a.states.pop(u,None)
  if t.startswith('/start'):
   a.s.event('start',f'استارت | کاربر {u}')
   with a.s.db() as db: first=db.execute('INSERT OR IGNORE INTO catalog_seen(uid) VALUES(?)',(u,)).rowcount==1
   if first:
    try: a.t.call('sendMessage',chat_id=u,text=sales_plus.msg(a.s,'welcome'),reply_markup={'remove_keyboard':True})
    except Failure: pass
   match=re.fullmatch(r'/start ref_([0-9]{1,14})',t)
   if match and first and enabled(a.s,'invite') and int(match[1])!=u:
    ref=int(match[1]);
    if a.s.rows('SELECT id FROM users WHERE id=?',(ref,)):
     with a.s.db() as db: db.execute('INSERT OR IGNORE INTO referrals(uid,referrer,created) VALUES(?,?,?)',(u,ref,int(time.time())))
  deep=re.fullmatch(r'/start plan_([1-9][0-9]{0,11})(?:_([A-Za-z0-9-]{1,24}))?',t)
  if deep and store_tools.on(a.s,'links'):
   store_tools.link_entry(a,u,int(deep[1]),deep[2] or 'direct')
   return True
  home(a,u); return True
 if t=='/admin': a.states.pop(u,None); admin_home(a,u); return True
 aliases={'/buy':'buy','🛒 خرید نمایندگی':'buy','/custom':'buy','🎨 پنل دلخواه':'buy','/trial':'trial','🎁 پنل تست':'trial','/orders':'orders','📋 سفارش‌های من':'orders','/support':'support','💬 پشتیبانی':'support','📘 راهنما':'guide'}
 if t in aliases: callback(a,u,'c:'+aliases[t]); return True
 if t.startswith(('/buy_','/custom ')) or t=='/confirm': raise Failure('برای خرید از منوی جدید استفاده کنید.')
 st=a.states.get(u)
 if st and st[0]=='spam_exempt':
  if u not in a.admins or st[-1]<time.monotonic():
   a.states.pop(u,None); raise Failure('زمان یا مجوز معافیت معتبر نیست.')
  store_tools.exemption(a.s,t,st[1]);callback(a,u,'c:aoptions');return True
 if st and st[0] in ('trial_quota','trial_reset_one'):
  if u not in a.admins or st[-1]<time.monotonic(): a.states.pop(u,None); raise Failure('زمان عملیات تمام شد.')
  if st[0]=='trial_quota': a.s.set(st[1],num(t,1,10 if st[1]=='trialmax' else 100))
  else:
   uid=num(t,1,10**14)
   if not a.s.rows('SELECT id FROM users WHERE id=?',(uid,)):raise Failure('کاربر پیدا نشد.')
   token=secrets.token_hex(4)
   a.states[u]=('trial_reset_one_confirm',uid,token,time.monotonic()+120)
   inline(a,u,f'سهمیه همه انواع تست برای کاربر {uid} ریست شود؟',[[button('تأیید ریست',f'c:aresetoneconfirm:{token}','danger')],[button('لغو','c:atrial')]])
   return True
  a.states.pop(u,None); inline(a,u,'✅ تنظیمات ذخیره شد.',[[button('بازگشت','c:atrial')]]); return True
 if st and st[0]=='catalog_amount':
  if st[3]<time.monotonic(): a.states.pop(u,None); raise Failure('زمان انتخاب تمام شد.')
  require(a.s,'buy'); show_quote(a,u,st[1],st[2],num(t,1,10**6)); return True
 if st and st[0]=='catalog_copy':
  if u not in a.admins or st[-1]<time.monotonic() or not store_tools.on(a.s,'copy'):raise Failure('کپی محصول در دسترس نیست.')
  i=store_tools.copy_product(a.s,st[1],t); a.states.pop(u,None)
  callback(a,u,f'c:apedit:{i}');return True
 if st and st[0] in ('catalog_product_name','catalog_product_field'):
  admin_product_text(a,u,t,st); return True
 if st and st[0]=='catalog_category':
  if u not in a.admins or st[1]<time.monotonic(): a.states.pop(u,None); raise Failure('زمان عملیات تمام شد.')
  Catalog(a.s).save_category(t,1); a.states.pop(u,None); callback(a,u,'c:acats'); return True
 return False

def current_allowed(a,sid=0): return {str(i) for i,_ in (a.bridge.configs(sid) if sid else a.bridge.configs())}
def save_existing(a,p,**changes):
 c=Catalog(a.s); data={k:p[k] for k in DEFAULT_PRODUCT}; data.update({k:v for k,v in changes.items() if k in DEFAULT_PRODUCT})
 return c.save_product(changes.get('category',p['category']),changes.get('name',p['name']),data,current_allowed(a,p['server_id']),p['id'])
def admin_product(a,u,parts):
 c=Catalog(a.s); op=parts[1]
 if op=='apnew':
  inline(a,u,'دسته محصول جدید را انتخاب کنید.',[[button(x['name'],f'c:apcatnew:{x["id"]}')] for x in c.categories()]+[[button('بازگشت','c:aprods')]]); return
 if op=='apcatnew':
  cat=c.category(parts[2]); a.states[u]=('catalog_product_name',cat['id'],time.monotonic()+900); inline(a,u,'نام محصول جدید را وارد کنید. محصول ابتدا غیرفعال است.',[[button('لغو','c:aprods','danger')]]); return
 if op=='apedit':
  a.states.pop(u,None); p=c.product(parts[2]); i=p['id']; rows=[[button('✏️ نام',f'c:apfield:{i}:name'),button('📝 توضیحات',f'c:apfield:{i}:description')],[button('📂 تغییر دسته',f'c:apmove:{i}'),button('🔌 انتخاب کانفیگ',f'c:apconfigs:{i}')],[button('📦 قیمت و حجم ثابت',f'c:apgroup:{i}:fixed'),button('📊 اعتبار حجمی',f'c:apgroup:{i}:gb')],[button('👥 تعرفه کاربر',f'c:apgroup:{i}:user'),button('⚙️ محدودیت‌ها',f'c:apgroup:{i}:limits')],[button('🎁 تنظیم تست',f'c:apgroup:{i}:trial')],[button('⏸ غیرفعال کردن' if p['active'] else '✅ فعال کردن',f'c:apactive:{i}','danger' if p['active'] else 'success')],[button('بازگشت','c:aprods')]]
  if store_tools.on(a.s,'archive'):rows.insert(-1,[button('حذف از فروشگاه',f'c:archive:product:{i}','danger')])
  if store_tools.on(a.s,'copy'):rows.insert(-1,[button('کپی محصول',f'c:apcopy:{i}')])
  inline(a,u,f'{p["name"]}\nدسته: {p["category_name"]}\nکانفیگ انتخاب‌شده: {len(p["inbounds"])}\nوضعیت: '+('فعال' if p['active'] else 'خاموش'),rows); return
 if op=='apcopy':
  if not store_tools.on(a.s,'copy'):raise Failure('تکثیر محصول خاموش است.')
  p=c.product(parts[2]); a.states[u]=('catalog_copy',p['id'],time.monotonic()+900)
  inline(a,u,'اسم نسخهٔ جدید رو بفرست. محصول به شکل پیش‌نویس ساخته می‌شه.',[[button('لغو',f'c:apedit:{p["id"]}')]]);return
 if op=='apmove':
  p=c.product(parts[2]); inline(a,u,'دسته جدید را انتخاب کنید.',[[button(x['name'],f'c:apmoveto:{p["id"]}:{x["id"]}')] for x in c.categories()]+[[button('بازگشت',f'c:apedit:{p["id"]}')]]); return
 if op=='apmoveto': p=c.product(parts[2]); save_existing(a,p,category=c.category(parts[3])['id']); admin_product(a,u,['c','apedit',str(p['id'])]); return
 if op=='apactive' or op=='atprod':
  p=c.product(parts[2]);
  if p['active']: c.toggle_product(p['id'])
  else: save_existing(a,p,active=True)
  admin_product(a,u,['c','apedit',str(p['id'])]); return
 if op=='apgroup':
  p=c.product(parts[2]); i=p['id']; group=parts[3]
  keys={'fixed':['fixed_gb','fixed_users','fixed_price'],'gb':['gb_min','gb_users','gb_rate'],'user':['user_min','user_rate'],'limits':['devices','days','stock','valid_days'],'trial':['trial_gb','trial_users','trial_hours']}[group]
  rows=[[button(FIELDS[k][0]+': '+str(p[k]),f'c:apfield:{i}:{k}')] for k in keys]
  if group=='trial': rows.append([button('پنل تست: '+('فعال' if p['trial_enabled'] else 'خاموش'),f'c:aptoggletrial:{i}'),button('کانفیگ تست: '+('فعال' if p['config_trial_enabled'] else 'خاموش'),f'c:aptoggleconfig:{i}')])
  inline(a,u,'هر مقدار را جداگانه تنظیم کنید. قیمت صفر یعنی غیرفعال؛ برای خرید ثابت ابتدا حجم یا سقف کاربر را تعیین کنید.',rows+[[button('بازگشت',f'c:apedit:{i}')]]); return
 if op=='aptoggleconfig': p=c.product(parts[2]); save_existing(a,p,config_trial_enabled=not p['config_trial_enabled']); admin_product(a,u,['c','apgroup',str(p['id']),'trial']); return
 if op=='aptoggletrial': p=c.product(parts[2]); save_existing(a,p,trial_enabled=not p['trial_enabled']); admin_product(a,u,['c','apgroup',str(p['id']),'trial']); return
 if op=='apfield':
  p=c.product(parts[2]); key=parts[3]
  if key not in (*FIELDS,'name','description'): raise Failure('گزینه نامعتبر.')
  label=FIELDS[key][0] if key in FIELDS else 'نام' if key=='name' else 'توضیحات'; a.states[u]=('catalog_product_field',p['id'],key,time.monotonic()+900); inline(a,u,f'{label}\nمقدار فعلی: {p[key]}\nمقدار جدید را وارد کنید.',[[button('لغو',f'c:apedit:{p["id"]}','danger')]]); return
 if op=='apconfigs':
  p=c.product(parts[2]); a.states[u]=('catalog_configs',p['id'],list(p['inbounds']),time.monotonic()+900); config_picker(a,u,0); return
 if op in ('apconfpage','apconfpick','apconfsave'):
  st=a.states.get(u)
  if not st or st[0]!='catalog_configs' or st[3]<time.monotonic() or st[1]!=num(parts[2],1): raise Failure('زمان انتخاب تمام شده؛ دوباره وارد محصول شوید.')
  if op=='apconfpage': config_picker(a,u,num(parts[3],0,1000)); return
  if op=='apconfpick':
   ident=str(num(parts[3],1,10**9));
   if ident not in current_allowed(a,c.product(st[1])['server_id']): raise Failure('کانفیگ دیگر موجود نیست.')
   if ident in st[2]: st[2].remove(ident)
   else: st[2].append(ident)
   config_picker(a,u,num(parts[4],0,1000)); return
  p=c.product(st[1]); save_existing(a,p,inbounds=st[2]); a.states.pop(u,None); admin_product(a,u,['c','apedit',str(p['id'])]); return
 raise Failure('گزینه نامعتبر.')
def config_picker(a,u,page):
 st=a.states[u]; i=st[1]; sid=Catalog(a.s).product(i)['server_id']; options=a.bridge.configs(sid) if sid else a.bridge.configs(); start=page*12
 if start>=len(options) and page: return config_picker(a,u,0)
 rows=[[button(('✅ ' if str(ident) in st[2] else '◻️ ')+str(label)[:45],f'c:apconfpick:{i}:{ident}:{page}')] for ident,label in options[start:start+12]]
 nav=[]
 if page: nav.append(button('◀ قبلی',f'c:apconfpage:{i}:{page-1}'))
 if start+12<len(options): nav.append(button('بعدی ▶',f'c:apconfpage:{i}:{page+1}'))
 if nav: rows.append(nav)
 inline(a,u,f'کانفیگ‌های اختصاصی محصول\n{len(st[2])} مورد انتخاب شده. تغییرات تا دکمه ذخیره اعمال نمی‌شوند.',rows+[[button('✅ ذخیره انتخاب‌ها',f'c:apconfsave:{i}','success')],[button('لغو',f'c:apedit:{i}','danger')]])
def admin_product_text(a,u,t,st):
 if u not in a.admins or st[-1]<time.monotonic(): a.states.pop(u,None); raise Failure('زمان عملیات تمام شد یا دسترسی ندارید.')
 c=Catalog(a.s)
 if st[0]=='catalog_product_name': i=c.save_product(st[1],t,DEFAULT_PRODUCT,set());
 else:
  p=c.product(st[1]); key=st[2]; value=t if key in ('name','description') else num(t,FIELDS[key][1],FIELDS[key][2]); i=save_existing(a,p,**{key:value})
 a.states.pop(u,None); admin_product(a,u,['c','apedit',str(i)])
