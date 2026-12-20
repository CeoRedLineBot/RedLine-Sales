"""Owner-only web management pages for 0.2."""
import time,datetime,html,secrets,re
import sales_plus as p
import receipt_plus
from catalog import FEATURES
from catalog_web import inp,select,hidden,section,e,toggle
from panel_adapter import Failure

NAV=[('/business','◈','تخفیف و کیف پول'),('/team','♙','مدیران'),('/servers','↔','چند پنل'),('/design','✧','متن و چیدمان'),('/campaigns','▥','پیام همگانی'),('/tickets-plus','▤','تیکت و تمدید'),('/finance','◉','آمار فروش'),('/maintenance','▣','پشتیبان')]
PATHS={x[0] for x in NAV}
def box(label,text='',name='body',limit=3000):return f'<label>{e(label)}<textarea name="{name}" rows="4" maxlength="{limit}">{e(text)}</textarea></label>'
def number(key,label,value=0,lo=0,hi=10**12):return inp(key,label,value,'number',f'min="{lo}" max="{hi}" required')
def confirm(label='عملیات را تأیید می‌کنم'):return f'<label class="check"><input type="checkbox" name="confirm" value="1" required>{e(label)}</label>'
def render(path,s,service,form):
 if path=='/business':
  coupons=s.rows('SELECT * FROM rls_coupon ORDER BY code'); out=''
  for x in coupons:
   end=datetime.datetime.fromtimestamp(x['expires']-1,datetime.timezone.utc).strftime('%Y-%m-%d') if x['expires'] else ''
   out+=f'<article><div class="item-head"><b>{e(x["code"])}</b><span>{x["value"]:,} | {"درصد" if x["kind"]=="percent" else "تومان"}</span></div>'+form('plus_coupon',hidden('code',x['code'])+select('kind','نوع',[('percent','درصد'),('fixed','مبلغ ثابت')],x['kind'])+number('value','مقدار',x['value'],1)+inp('end','انقضا (UTC، خالی = بدون تاریخ)',end,'date')+number('lim','تعداد استفاده (۰ نامحدود)',x['lim'])+toggle('active','فعال',x['active']),'ذخیره')+'</article>'
  new=inp('code','کد انگلیسی',extra='required maxlength="30"')+select('kind','نوع',[('percent','درصد'),('fixed','مبلغ ثابت')],'percent')+number('value','تخفیف',10,1)+inp('end','انقضا (UTC؛ خالی = بدون تاریخ)','','date')+number('lim','سقف استفاده (۰ نامحدود)')+hidden('active',1)
  wallets=s.rows('SELECT uid,balance FROM rls_wallet ORDER BY balance DESC LIMIT 50')
  w=number('uid','شناسه کاربر',0,1,10**14)+select('sign','عملیات',[('add','افزایش'),('subtract','کاهش')],'add')+number('amount','مبلغ تومان',1000,1)+hidden('token',secrets.token_hex(16))+confirm()
  pricing=number('uid','شناسه کاربر',0,1,10**14)+number('pid','شناسه محصول',0,1)+select('mode','نوع نرخ',[('fixed','ثابت'),('gb','هر گیگ'),('user','هر کاربر')],'fixed')+number('price','قیمت اختصاصی (۰ حذف)',0)
  return section('کد تخفیف',form('plus_coupon',new,'ساخت کد')+out,'تخفیف روی قیمت نهایی اعمال می‌شود؛ حداقل پرداخت ۱ تومان. سفارش‌های باز نیز سهمیه کد را رزرو می‌کنند.')+section('کیف پول',form('plus_wallet',w,'ثبت تغییر موجودی')+''.join(f'<p>کاربر {r["uid"]} · {r["balance"]:,} تومان</p>' for r in wallets),'شارژ مشتری با رسید بانکی تأیید می‌شود. افزایش/کاهش دستی در دفتر ثبت تراکنش‌ها ذخیره می‌شود.')+section('تعرفه اختصاصی',form('plus_price',pricing,'ذخیره نرخ')+''.join(f'<p>کاربر {r["uid"]} | محصول #{r["pid"]} | {e(r["mode"])} | {r["price"]:,} تومان</p>' for r in s.rows('SELECT * FROM rls_price LIMIT 100')))+section('پورسانت معرفی',form('plus_referral',number('percent','درصد از خرید تحویل‌شده',s.get('referral_percent') or 0,0,30),'ذخیره'),'فقط برای خرید تحویل‌شده و یک‌بار به کیف پول معرف اضافه می‌شود.')
 if path=='/team':
  rows=s.rows('SELECT * FROM rls_roles ORDER BY uid')
  return section('سطح دسترسی مدیران',form('plus_role',number('uid','شناسه عددی',0,1,10**14)+select('role','نقش',[('payment','پرداخت'),('support','پشتیبانی'),('report','آمار'),('remove','حذف دسترسی')],'payment')+confirm(),'اعمال نقش')+''.join(f'<p>{r["uid"]} | {e(r["role"])}</p>' for r in rows),'مالک‌های اصلی از تنظیمات نصب تعیین شده‌اند. نقش‌های محدود فقط در تلگرام مجازند؛ وب‌پنل مخصوص مالک اصلی است. کاربران جدید ابتدا ربات را Start کنند.')
 if path=='/servers':
  fields=inp('name','نام سرور',extra='required')+inp('url','ریشه HTTPS پنل',extra='required')+inp('username','نام کاربری مدیر',extra='required autocomplete="off"')+inp('password','رمز پنل','','password','required autocomplete="new-password"')+inp('otp','کد ۲FA در صورت نیاز')
  return section('پنل‌های متصل',form('plus_server',fields,'اتصال و اعتبارسنجی')+''.join(f'<article><b>{r["id"]} · {e(r["name"])}</b><p class="ltr">{e(r["url"] or "تنظیم نشده")}</p></article>' for r in p.servers(s)),'برای تمدید نشست یک سرور، همان آدرس را دوباره وارد کنید. محصولات در زمان ثبت سفارش به شناسه سرور مشخص متصل می‌شوند؛ حذف و جابه‌جایی سرورهای فعال مجاز نیست.')
 if path=='/design':
  texts=s.get('rls_texts') or {}; rows=''
  for k,default in p.TEXTS.items():rows+=box(p.TEXT_LABELS.get(k,k),texts.get(k,s.get('welcome') if k=='welcome' else default),'text_'+k)
  layout='\n'.join(' '.join(r) for r in (s.get('rls_layout_draft') or p.layouts(s,FEATURES)))
  icons=s.get('rls_emojis') or {}
  menu_rows=''.join(inp('emoji_'+k,f'ایموجی اختصاصی {FEATURES[k][0]}',icons.get(k,''),extra='maxlength="24"') for k in FEATURES)
  return section('ویرایش متن پیام‌ها',form('plus_texts',rows,'ذخیره متن‌ها'),'متغیرهای داخل آکولاد را نگه دارید. متن ساده است و HTML اجرا نمی‌شود.')+section('دلیل‌های رد رسید',form('plus_reasons',''.join(inp('reason_'+k,v,receipt_plus.reasons(s)[k],extra='maxlength="100" required') for k,v in receipt_plus.REASONS.items()),'ذخیره دلیل‌ها'))+section('چیدمان منوی تلگرام',form('plus_layout',box('هر سطر یک ردیف؛ کلیدها با فاصله',layout,'layout'),'ذخیره پیش‌نویس')+f'<pre>{e(layout)}</pre>'+form('plus_publish_layout',confirm('پیش‌نمایش را بررسی کردم'),'انتشار چیدمان'),'همه کلیدها یک بار؛ هر ردیف حداکثر چهار دکمه. تغییر رنگ و متن دکمه از صفحه ظاهر فروشگاه.')+section('بنر و ایموجی',form('plus_icons',inp('banner','شناسه فایل تلگرام بنر (یا خالی)',s.get('rls_banner') or '')+menu_rows,'ذخیره')+'<p>با /admin در خود ربات هم می‌توانید تصویر بنر بفرستید. نمایش ایموجی پریمیوم تابع مجوزهای تلگرام است.</p>')+section('پیش‌نمایش',form('plus_preview',number('uid','شناسه مالک تلگرام',0,1,10**14),'ارسال پیش‌نمایش خصوصی'))
 if path=='/campaigns':
  rows=s.rows('SELECT c.id,c.target,c.created,d.status,count(*) n FROM rls_campaigns c LEFT JOIN rls_delivery d ON d.campaign=c.id GROUP BY c.id,d.status ORDER BY c.id DESC LIMIT 100')
  return section('ارسال پیام همگانی',form('plus_campaign',select('target','گروه مخاطب',[('all','همه'),('buyers','خریداران'),('nonbuyers','بدون خرید'),('wallet','دارای موجودی')],'all')+box('متن پیام')+confirm('متن را بررسی کردم و ارسال را تأیید می‌کنم'),'قرار دادن در صف')+''.join(f'<p>#{r["id"]} | {e(r["target"])} | {e(r["status"])}: {r["n"]}</p>' for r in rows),'ارسال تدریجی است. کاربران مسدودشده حذف می‌شوند؛ ارسال نامشخص خودکار تکرار نمی‌شود.')
 if path=='/tickets-plus':
  rows=s.rows("SELECT * FROM rls_tickets ORDER BY id DESC LIMIT 50"); out=''
  for r in rows:
   messages=s.rows('SELECT * FROM rls_messages WHERE ticket=? ORDER BY id DESC LIMIT 5',(r['id'],))
   out+=f'<article><b>#{r["id"]} | کاربر {r["uid"]} | {e(r["status"])}</b>'+''.join(f'<p>{e(x["body"])}</p>' for x in reversed(messages))+(form('plus_ticket',hidden('id',r['id'])+box('پاسخ'),'ارسال پاسخ')+form('plus_ticket_close',hidden('id',r['id']),'بستن تیکت') if r['status']=='open' else '')+'</article>'
  req=s.rows('SELECT * FROM rls_service_requests ORDER BY id DESC LIMIT 50')
  return section('تیکت‌ها',out or 'تیکت ثبت نشده.')+section('تمدید و افزایش حجم',''.join(f'<article><b>#{r["id"]} | پنل #{r["order_id"]} | کاربر {r["uid"]}</b><p>{e(r["kind"])} · {e(r["status"])}</p>'+(form('plus_request_close',hidden('id',r['id'])+confirm('رسیدگی انجام شد'),'بستن درخواست') if r['status']=='open' else '')+'</article>' for r in req) or 'درخواستی ثبت نشده.','درخواست به پشتیبانی ارسال می‌شود. برای پنل‌های اعتبار حجمیِ سازگار، افزایش اعتبار و تمدید حجمی خودکار انجام می‌شود. موارد ناسازگار به صورت درخواست پشتیبانی ثبت می‌شوند.')
 if path=='/finance':
  return section('آمار فروش تحویل‌شده بعد از ارتقا',''.join(f'<div class="stat"><small>{e(label)}</small><strong>{total:,} تومان</strong><span>{count} سفارش</span></div>' for label,count,total in p.stats(s)))+section('مجموع کیف پول کاربران',f'<p>{s.rows("SELECT coalesce(sum(balance),0) n FROM rls_wallet")[0]["n"]:,} تومان</p>')+section('آخرین پرداخت‌ها',''.join(f'<p>کاربر {r["uid"]} | {r["amount"]:+,} تومان | {e(r["ref"])}</p>' for r in s.rows('SELECT * FROM rls_ledger ORDER BY id DESC LIMIT 50')))
 if path=='/maintenance':
  from pathlib import Path
  backups=sorted(Path(s.path).parent.glob('rls-backup-*.sqlite3'),reverse=True)[:30]
  return section('بکاپ دیتابیس',form('plus_backup','','تهیه بکاپ')+''.join(f'<p class="ltr">{e(x.name)}</p>' for x in backups),'فایل‌ها محرمانه و شامل اطلاعات مشتریان و توکن هستند. از طریق SSH امن دریافت کنید. نشست‌های پنل و گواهی TLS جدا از دیتابیس‌اند.')+section('بازیابی آفلاین','<pre>redline-sales stop\nredline-sales restore نام-فایل-بکاپ\nredline-sales start</pre><p>بازیابی تاریخچه مالی را عقب می‌برد و حساب‌های ساخته شده در پنل‌های اصلی را برنمی‌گرداند. قبل از بازیابی، وضعیت واقعی پرداخت‌ها را تطبیق دهید.</p>')
 raise Failure('صفحه نامعتبر.')
def action(a,s,service,d,vals):
 if not a or not a.startswith('plus_'):return False
 def check():
  if d.get('confirm')!='1':raise Failure('تأیید لازم است.')
 if a=='plus_coupon':
  k=p.code(d['code']);kind=d['kind']
  if kind not in ('percent','fixed'):raise Failure('نوع تخفیف نامعتبر.')
  value=p.n(d['value'],1,100 if kind=='percent' else 10**12);end=d.get('end','')
  exp=int(datetime.datetime.fromisoformat(end).replace(tzinfo=datetime.timezone.utc).timestamp())+86400 if end else 0
  with s.db() as c:c.execute('INSERT INTO rls_coupon VALUES(?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET kind=excluded.kind,value=excluded.value,expires=excluded.expires,lim=excluded.lim,active=excluded.active',(k,kind,value,exp,p.n(d['lim'],0,10**6),p.n(d['active'],0,1)))
 elif a=='plus_wallet':
  check();token=d['token']
  if not re.fullmatch(r'[a-f0-9]{32}',token) or d['sign'] not in ('add','subtract'):raise Failure('ورودی نامعتبر.')
  p.adjust(s,p.n(d['uid'],1,10**14),p.n(d['amount'],1)*(1 if d['sign']=='add' else -1),'adjust:'+token)
 elif a=='plus_price':
  u=p.n(d['uid'],1,10**14);pid=p.n(d['pid'],1);mode=d['mode'];price=p.n(d['price'])
  if mode not in ('fixed','gb','user') or not s.rows('SELECT id FROM users WHERE id=?',(u,)) or not s.rows('SELECT id FROM products WHERE id=?',(pid,)):raise Failure('کاربر یا محصول نامعتبر.')
  with s.db() as c:
   if price:c.execute('INSERT INTO rls_price VALUES(?,?,?,?) ON CONFLICT(uid,pid,mode) DO UPDATE SET price=excluded.price',(u,pid,mode,price))
   else:c.execute('DELETE FROM rls_price WHERE uid=? AND pid=? AND mode=?',(u,pid,mode))
 elif a=='plus_referral':s.set('referral_percent',p.n(d['percent'],0,30))
 elif a=='plus_role':
  check();u=p.n(d['uid'],1,10**14);role=d['role']
  if role not in ('payment','support','report','remove') or u in service.admins:raise Failure('نقش یا شناسه نامعتبر.')
  with s.db() as c:
   if role=='remove':c.execute('DELETE FROM rls_roles WHERE uid=?',(u,))
   else:c.execute('INSERT INTO rls_roles VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET role=excluded.role',(u,role))
 elif a=='plus_server':service.bridge.authorize_extra(d['name'],d['url'],d['username'],d['password'],lambda:d.get('otp',''))
 elif a=='plus_texts':
  texts={k:p.template(k,d.get('text_'+k,'')) for k,v in p.TEXTS.items()};s.set('rls_texts',texts)
  s.set('welcome',texts['welcome'])
 elif a=='plus_reasons':s.set('rls_reasons',{k:d.get('reason_'+k,'').strip()[:100] or v for k,v in receipt_plus.REASONS.items()})
 elif a=='plus_layout':s.set('rls_layout_draft',p.validate_layout(d['layout'],FEATURES))
 elif a=='plus_publish_layout':
  check();draft=s.get('rls_layout_draft')
  if not draft:raise Failure('پیش‌نویس وجود ندارد.')
  s.set('rls_layout',draft);s.set('rls_layout_draft',None)
 elif a=='plus_icons':
  icons={}
  for k in FEATURES:
   x=d.get('emoji_'+k,'').strip()
   if x and not re.fullmatch(r'[0-9]{5,24}',x):raise Failure('شناسه ایموجی باید عددی باشد.')
   if x:icons[k]=x
  banner=d.get('banner','').strip()
  if banner and not re.fullmatch(r'[A-Za-z0-9_-]{10,250}',banner):raise Failure('شناسه فایل بنر نامعتبر.')
  s.set('rls_banner',banner);s.set('rls_emojis',icons)
 elif a=='plus_preview':
  uid=p.n(d['uid'],1,10**14)
  if uid not in service.admins:raise Failure('پیش‌نمایش فقط برای مالک ارسال می‌شود.')
  import catalog
  catalog.home(service,uid,preview=True)
 elif a=='plus_campaign':check();p.campaign(s,d['body'],d['target'])
 elif a in ('plus_ticket','plus_ticket_close'):
  i=p.n(d['id'],1);r=s.rows('SELECT * FROM rls_tickets WHERE id=?',(i,))
  if not r:raise Failure('تیکت پیدا نشد.')
  if a=='plus_ticket_close':
   with s.db() as c:c.execute("UPDATE rls_tickets SET status='closed' WHERE id=?",(i,))
  else:
   p.ticket(s,r[0]['uid'],d['body'],i,-1)
   try:service.send(r[0]['uid'],f'پاسخ تیکت #{i}:\n'+d['body'][:3000])
   except Exception:s.event('error',f'ارسال پاسخ تیکت #{i} ناموفق.')
 elif a=='plus_request_close':
  check()
  with s.db() as c:c.execute("UPDATE rls_service_requests SET status='closed' WHERE id=?",(p.n(d['id'],1),))
 elif a=='plus_backup':p.backup(s)
 else:raise Failure('عملیات نامعتبر.')
 return True
