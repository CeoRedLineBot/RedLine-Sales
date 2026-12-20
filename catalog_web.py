"""Catalogue admin pages and mutation handlers, using existing auth/CSRF."""
import html, json
from catalog import Catalog, DEFAULT_PRODUCT, FIELDS, FEATURES, menu, name, flag, num
from panel_adapter import Failure
import sales_plus
import store_tools as tools

def e(v): return html.escape(str(v),quote=True)
def hidden(k,v): return f'<input type="hidden" name="{k}" value="{e(v)}">'
def inp(k,label,v='',typ='text',extra=''):
 return f'<label>{e(label)}<input name="{k}" type="{typ}" value="{e(v)}" {extra}></label>'
def select(k,label,choices,value):
 return f'<label>{e(label)}<select name="{k}">'+''.join(f'<option value="{e(x)}" {"selected" if str(x)==str(value) else ""}>{e(t)}</option>' for x,t in choices)+'</select></label>'
def toggle(k,label,v): return select(k,label,[(0,'خاموش'),(1,'فعال')],int(bool(v)))
def section(title,body,desc=''): return f'<section><h2>{e(title)}</h2>{f"<p>{e(desc)}</p>" if desc else ""}{body}</section>'
def archive_form(form,kind,i,archived=False):
 label='بازیابی مورد' if archived else 'حذف از فروشگاه و انتقال به بایگانی'
 return form('catalog_archive',hidden('kind',kind)+hidden('id',i)+hidden('archive',0 if archived else 1)
             +f'<label class="check"><input type="checkbox" name="confirm" value="1" required>{label}</label>',label)
def render(path,s,service,form,query):
 c=Catalog(s)
 cfg=tools.settings(s)
 if path=='/categories':
  cats=c.categories()
  def parents(i=0):return [(0,'دسته اصلی')]+[(x['id'],x['name']) for x in cats if not x['parent_id'] and x['id']!=i]
  parent=select('parent_id','دسته بالادست',parents(),0) if cfg['subcategories'] else ''
  out=section('دسته جدید',form('category_save',inp('name','نام دسته، مثلاً پنل مستقیم',extra='required maxlength="60"')+parent+toggle('active','نمایش در فروشگاه',True),'ایجاد دسته'),'خاموش کردن دسته، محصولات و زیردسته‌های آن را از خرید و تست پنهان می‌کند.')
  items=''
  for x in cats:
   parent=select('parent_id','دسته بالادست',parents(x['id']),x['parent_id'] or 0) if cfg['subcategories'] else ''
   items+=f'<article><div class="item-head"><b>{e(x["name"])}</b><span class="tag {"green" if x["active"] else "muted"}">{"فعال" if x["active"] else "خاموش"}</span></div>'+form('category_save',hidden('id',x['id'])+'<div class="fields">'+inp('name','نام دسته',x['name'],extra='required maxlength="60"')+parent+toggle('active','وضعیت',x['active'])+'</div>','ذخیره دسته')
   if cfg['archive']:items+=archive_form(form,'category',x['id'])
   items+='</article>'
  archived=''.join(f'<article><b>{e(x["name"])}</b>'+archive_form(form,'category',x['id'],True)+'</article>' for x in c.categories(archived=True)) if cfg['archive'] else ''
  return out+section('دسته‌های موجود',items or '<div class="empty">هنوز دسته‌ای ایجاد نشده است.</div>')+(section('بایگانی دسته‌ها',archived) if archived else '')
 if path=='/products':
  cats=c.categories(); products=c.products(); target=query.get('edit',[''])[0]
  term=query.get('q',[''])[0].strip()[:100] if cfg['product_search'] else ''
  search=f'<form method="get" action="/products">{inp("q","جست‌وجوی نام محصول یا دسته",term,extra="maxlength=100")}<button>جست‌وجو</button></form>' if cfg['product_search'] else ''
  counts={}
  reserved={}
  limited={p['id'] for p in products if p['stock']}
  if cfg['open_counts'] or limited:
   active_states=('awaiting_receipt','pending','provisioning','review')
   active_sql="status IN ('awaiting_receipt','pending','provisioning','review')"
   where = f'({active_sql})' if cfg['open_counts'] else '0'
   if limited:where += " OR (kind='purchase' AND status!='rejected')"
   for order in s.rows('SELECT kind,status,spec FROM orders WHERE '+where):
    spec=json.loads(order['spec'])
    pid=spec.get('product_id')
    if not pid:continue
    if cfg['open_counts'] and order['status'] in active_states:counts[pid]=counts.get(pid,0)+1
    if pid in limited and order['kind']=='purchase' and not spec.get('operation'):reserved[pid]=reserved.get(pid,0)+1
  banner='<div class="catalog-intro"><div><span class="eyebrow">PRODUCT STUDIO</span><h2>هر محصول، یک مجموعه کانفیگ اختصاصی</h2><p>دسته ← محصول ← نوع خرید ← کانفیگ ← انتشار</p></div><a class="button secondary" href="/categories">مدیریت دسته‌ها</a></div>'
  archived=''.join(f'<article><b>{e(x["name"])}</b>'+archive_form(form,'product',x['id'],True)+'</article>' for x in c.products(archived=True)) if cfg['archive'] else ''
  archive_listing=section('بایگانی محصولات',archived) if archived else ''
  if not cats: return banner+section('شروع فروشگاه','<p>ابتدا یک دسته ایجاد کنید.</p><a class="button" href="/categories">مدیریت دسته‌ها</a>')+archive_listing
  items=''
  for p in products:
   if term and term.casefold() not in (p['category_name']+' '+p['name']).casefold():continue
   remaining=max(0,p['stock']-reserved.get(p['id'],0)) if p['stock'] else None
   visible=p['active'] and p['category_active'] and p['parent_active'] and not (p['category_archived'] or p['parent_archived'])
   items+=f'<article><div class="item-head"><b>{e(p["name"])}</b><span class="tag {"green" if visible else "muted"}">{"در فروشگاه" if visible else "پنهان"}</span></div><p>{e(p["category_name"])} · {len(p["inbounds"])} کانفیگ · {"تست فعال" if p["trial_enabled"] else "بدون تست"} · موجودی: {"نامحدود" if remaining is None else remaining}</p><p>ثابت: {p["fixed_price"]:,} | هر گیگ: {p["gb_rate"]:,} | هر کاربر: {p["user_rate"]:,} تومان</p><a class="button secondary" href="/products?edit={p["id"]}">ویرایش محصول و کانفیگ</a>'
   if cfg['copy']:items+=form('product_copy',hidden('id',p['id'])+inp('name','اسم محصول جدید',extra='required maxlength="60"'),'کپی به صورت پیش‌نویس')
   if cfg['open_counts']:items+=f'<p>سفارش باز: {counts.get(p["id"],0)}</p>'
   if cfg['archive']:items+=archive_form(form,'product',p['id'])
   items+='</article>'
  listing=section('محصولات شما','<a class="button" href="/products?edit=new">＋ ایجاد محصول جدید</a>'+search+ (items or '<div class="empty">محصولی با این مشخصات پیدا نشد.</div>'))+archive_listing
  if not target: return banner+listing
  p={**DEFAULT_PRODUCT,'id':0,'name':'','category':cats[0]['id']} if target=='new' else c.product(target)
  sid=num(query.get('server',[p['server_id']])[0],0,10**9); sales_plus.server(s,sid)
  links=' '.join(f'<a class="button secondary" href="/products?edit={e(target)}&amp;server={r["id"]}">{e(r["name"])}</a>' for r in sales_plus.servers(s))
  if sid!=p['server_id']:p={**p,'inbounds':[],'server_id':sid}
  try: configs=service.bridge.configs(sid) if sid else service.bridge.configs(); error=''
  except Exception: configs=[]; error='دریافت کانفیگ‌ها ناموفق بود. اتصال را بررسی کنید؛ برای ذخیره محصول باید فهرست معتبر از پنل دریافت شود.'
  def nums(keys): return '<div class="fields">'+''.join(inp(k,FIELDS[k][0],p[k],'number',f'min="{FIELDS[k][1]}" max="{FIELDS[k][2]}"'+('' if k in ('devices','trial_gb','trial_users','trial_hours') else ' required')) for k in keys)+'</div>'
  checks='<div class="config-grid">'+''.join(f'<label class="config-option"><input type="checkbox" name="inbounds" value="{e(i)}" {"checked" if i in p["inbounds"] else ""}><span><b>{e(n)}</b><small>#{e(i)}</small></span></label>' for i,n in configs)+'</div>'
  if error: checks=f'<p class="notice">{e(error)} <a href="/connection">اتصال پنل</a></p>'
  content=hidden('id',p['id'])+hidden('server_id',sid)+f'<p>سرور: {e(sales_plus.server(s,sid)["name"])}</p>'+links+'<div class="step-heading"><span>۱</span> مشخصات محصول</div><div class="fields">'+select('category','دسته',[(x['id'],x['name']) for x in cats],p['category'])+inp('name','نام محصول',p['name'],extra='required maxlength="60"')+'</div><label>توضیحات مشتری<textarea name="description" maxlength="1000" rows="3">'+e(p['description'])+'</textarea></label>'
  content+='<div class="step-heading"><span>۲</span> روش‌های فروش و قیمت</div><p>قیمت صفر یعنی این روش فروش غیرفعال است. مبالغ تومان هستند؛ خرید حجمی، اعتبار پیش‌پرداخت است.</p><div class="product-block"><h3>خرید ثابت</h3>'+nums(['fixed_price','fixed_gb','fixed_users'])+'</div><div class="product-block"><h3>اعتبار حجمی</h3>'+nums(['gb_rate','gb_min','gb_users'])+toggle('payg','اعمال تنظیمات Pay As You Go روی اعتبار حجمی',p['payg'])+'</div><div class="product-block"><h3>خرید به‌ازای تعداد کاربر</h3>'+nums(['user_rate','user_min'])+'</div>'+nums(['devices','days','stock','valid_days'])
  content+='<div class="step-heading"><span>۳</span> کانفیگ‌های اختصاصی</div><p>فقط موارد تیک‌خورده هنگام ساخت نماینده ارسال می‌شوند. انتخاب خودکار همه وجود ندارد.</p>'+checks+'<div class="step-heading"><span>۴</span> تنظیم پنل تست</div>'+toggle('trial_enabled','پنل تست این محصول',p['trial_enabled'])+toggle('config_trial_enabled','کانفیگ تست این محصول',p['config_trial_enabled'])+nums(['trial_gb','trial_users','trial_hours'])+'<p>هر نوع تست برای همین محصول مستقل است. سهمیه و تنظیمات سراسری در صفحه پنل تست قرار دارد.</p><div class="step-heading"><span>۵</span> انتشار</div>'+toggle('active','نمایش محصول در ربات',p['active'])
  return banner+section('ایجاد محصول' if not p['id'] else 'ویرایش '+p['name'],form('product_save',content,'ذخیره محصول') if not error else form('product_save',content,'ذخیره محصول (نیازمند اتصال)'))+listing
 if path=='/storefront':
  m=menu(s); content=inp('brand','نام فروشگاه',s.get('store_brand') or 'RedLine Sales',extra='maxlength="60" required')+'<label>متن خوشامدگویی<textarea name="welcome" rows="4" maxlength="500">'+e(s.get('welcome'))+'</textarea></label><label>راهنمای اتصال<textarea name="guide" rows="4" maxlength="1500">'+e(s.get('catalog_guide') or '')+'</textarea></label>'
  rows=''
  for k,v in m.items():
   rows+='<div class="product-block"><h3>'+e(FEATURES[k][0])+'</h3><div class="fields">'+toggle('on_'+k,'نمایش',v['enabled'])+inp('label_'+k,'متن دکمه',v['label'],extra='required maxlength="40"')+select('style_'+k,'رنگ',[('primary','آبی'),('success','سبز'),('danger','قرمز'),('default','پیش‌فرض')],v['style'])+'</div></div>'
  return section('برند و متن‌های فروشگاه',form('storefront_save',content+rows,'ذخیره ظاهر و امکانات'),'دکمه‌های خاموش از منو حذف می‌شوند و فراخوانی مستقیم آن‌ها نیز غیرفعال است. سفارش قبلی همچنان قابل تکمیل است.')
 raise Failure('صفحه نامعتبر.')

def action(a,s,service,d,vals):
 c=Catalog(s)
 if a=='category_save':
  parent=d.get('parent_id') if tools.on(s,'subcategories') else None
  c.save_category(d['name'],d['active'],d.get('id',0),parent); return True
 if a=='catalog_archive':
  if not tools.on(s,'archive') or d.get('confirm')!='1' or d.get('kind') not in ('category','product'):raise Failure('بایگانی در دسترس نیست یا تأیید نشده.')
  c.set_archived(d['kind'],d['id'],flag(d['archive']));return True
 if a=='product_copy':
  if not tools.on(s,'copy'):raise Failure('تکثیر محصول خاموش است.')
  tools.copy_product(s,d['id'],d['name']);return True
 if a=='product_save':
  sid=num(d.get('server_id',0),0,10**9); allowed={str(i) for i,_ in (service.bridge.configs(sid) if sid else service.bridge.configs())}; data={**d,'inbounds':vals.get('inbounds',[])}; c.save_product(d['category'],d['name'],data,allowed,d.get('id',0)); return True
 if a=='storefront_save':
  out={}
  for k in FEATURES:
   style=d['style_'+k]
   if style not in ('primary','success','danger','default'): raise Failure('رنگ نامعتبر.')
   out[k]={'enabled':flag(d['on_'+k]),'label':name(d['label_'+k],40),'style':style}
  brand=name(d['brand']); welcome=d['welcome'].strip()[:500]; guide=d['guide'].strip()[:1500]
  if not welcome: raise Failure('متن خوشامدگویی لازم است.')
  with s.db() as db: db.executemany('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',[(k,json.dumps(v,ensure_ascii=False)) for k,v in [('store_brand',brand),('welcome',welcome),('catalog_guide',guide),('catalog_menu',out)]])
  return True
 return False
