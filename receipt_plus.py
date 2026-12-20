"""Private payment moderation and support UI. All mutating callbacks recheck role and state."""
import re, json, time, secrets
from panel_adapter import Failure
import sales_plus as p
import store_tools

WIZARDS={
 'coupon':('plus_coupon', [('code','کد انگلیسی تخفیف'),('kind','نوع: percent درصدی یا fixed مبلغ ثابت'),('value','مقدار تخفیف'),('end','تاریخ انقضا میلادی YYYY-MM-DD یا - بدون تاریخ'),('lim','حداکثر دفعات استفاده (۰ نامحدود)'),('active','وضعیت: ۱ فعال، ۰ خاموش')]),
 'wallet':('plus_wallet',[('uid','شناسه عددی مشتری'),('sign','add افزایش یا subtract کاهش'),('amount','مبلغ تومان')]),
 'role':('plus_role',[('uid','شناسه عددی مدیر'),('role','payment پرداخت، support پشتیبانی، report آمار، remove حذف')]),
 'price':('plus_price',[('uid','شناسه مشتری'),('pid','شناسه محصول'),('mode','fixed ثابت، gb هر گیگ، user هر کاربر'),('price','نرخ اختصاصی تومان؛ صفر حذف نرخ')]),
 'referral':('plus_referral',[('percent','درصد پورسانت (۰ تا ۳۰)')]),
 'channel':('channel',[('channel','شناسه کانال با @ یا - غیرفعال')]),
 'backup':('plus_backup',[])
}
REASONS={'amount':'مبلغ واریزی اشتباه است','unclear':'تصویر رسید خوانا نیست','missing':'واریز در حساب مشاهده نشد','duplicate':'رسید تکراری است','invalid':'رسید معتبر نیست','other':'اطلاعات پرداخت ناقص است'}
def reasons(s):return {k:(s.get('rls_reasons') or {}).get(k,v) for k,v in REASONS.items()}
def btn(label,action,style=None):
 d={'text':label,'callback_data':action}
 if style:d['style']=style
 return d
def kb(rows):return {'inline_keyboard':rows}
def caption(o,status='',store=None):
 spec=json.loads(o['spec'])
 name=spec.get('name','شارژ کیف پول' if o['kind']=='topup' else 'سفارش')[:100]
 status=status or ('در انتظار بررسی' if o['status']=='pending' else o['status'])
 duplicate=store_tools.receipt_duplicate(store,o) if store else None
 warning=f'⚠️ تصویر مشابه رسید سفارش #{duplicate}\n' if duplicate else ''
 return (warning+p.msg(store,'receipt_caption',id=o['id'],uid=o['uid'],name=name,price=f'{o["price"]:,}',status=status))[:1000] if store else f'رسید #{o["id"]} | {status}'
def eligible(o): return o['kind'] in ('purchase','topup') and o['status']=='pending' and bool(o['receipt'])
def buttons(o):
 i=o['id'];return kb([[btn('✅ تأیید',f'p:approve:{i}','success'),btn('❌ رد',f'p:reason:{i}','danger')]]) if eligible(o) else kb([])
def photo(a,chat,o,thread=None):
 if not o['receipt']:raise Failure('رسید وجود ندارد.')
 opts=dict(chat_id=chat,photo=o['receipt'],caption=caption(o,store=a.s),reply_markup=buttons(o))
 if thread:opts['message_thread_id']=thread
 a.t.call('sendPhoto',**opts)
def recipients(a,cap):
 return set(a.admins)|{r['uid'] for r in a.s.rows('SELECT uid FROM rls_roles WHERE role=?',(cap,))}
def notify_receipt(a,i):
 o=a.s.find_order(i)
 for u in recipients(a,'payment'):
  try:photo(a,u,o)
  except Exception:a.s.event('error',f'ارسال خصوصی رسید #{i} به مدیر ناموفق؛ از صف رسیدها استفاده کنید.')
def queue(a,u):
 if not p.can(a,u,'payment'):raise Failure('دسترسی ندارید.')
 cfg=store_tools.settings(a.s)
 ordering='coalesce((SELECT received FROM rls_receipt_images WHERE order_id=orders.id),created), id' if cfg['receipt_age'] else 'id'
 rows=a.s.rows("SELECT * FROM orders WHERE kind IN ('purchase','topup') AND status='pending' AND receipt!='' ORDER BY "+ordering+" LIMIT 40")
 buttons=[]
 for o in rows:
  label=f'#{o["id"]} | {o["price"]:,} تومان'
  if cfg['receipt_age']:
   age=store_tools.receipt_age(a.s,o)
   label+=f' | {age} دقیقه'+(' ⚠️' if age>=cfg['receipt_alert'] else '')
  buttons.append([btn(label,f'p:view:{o["id"]}')])
 a.t.call('sendMessage',chat_id=u,text='🧾 رسیدهای منتظر بررسی' if rows else '✅ رسید معلقی نیست.',reply_markup=kb(buttons+[[btn('بازگشت','p:admin')]]))
def ack(a,q,message='',alert=False):
 try:a.t.call('answerCallbackQuery',callback_query_id=q['id'],text=message[:180],show_alert=alert)
 except Exception:pass
def change(a,q,rows=None,status=None,o=None):
 m=q['message'];opts=dict(chat_id=m['chat']['id'],message_id=m['message_id'],reply_markup=kb(rows or []))
 try:
  if status and o:a.t.call('editMessageCaption',caption=caption(o,status,a.s),**opts)
  else:a.t.call('editMessageReplyMarkup',**opts)
 except Exception:pass
def layout_editor(a,u):
 import catalog
 if not p.owner(a,u):raise Failure('فقط مالک.')
 rows=a.s.get('rls_layout_draft') or p.layouts(a.s,catalog.FEATURES)
 flat=[k for r in rows for k in r]
 menu=catalog.menu(a.s)
 controls=[[btn(menu[k]['label'],'p:layout'),btn('⬆',f'p:move:{k}:up'),btn('⬇',f'p:move:{k}:down')] for k in flat]
 controls += [[btn('تنظیم ردیف‌ها','p:layouttext'),btn('پیش‌نمایش','p:preview')],[btn('✅ انتشار','p:publishlayout','success'),btn('بازگشت','p:admin')]]
 a.t.call('sendMessage',chat_id=u,text='چیدمان پیش‌نویس: ترتیب دکمه‌ها را با فلش‌ها عوض کنید. برای تنظیم تعداد دکمه هر ردیف، تنظیم ردیف‌ها را بزنید.',reply_markup=kb(controls))
def admin(a,u):
 a.states.pop(u,None)
 r=p.role(a,u)
 if not r:raise Failure('دسترسی ندارید.')
 rows=[]
 if p.can(a,u,'payment'):rows.append([btn('🧾 رسیدهای معلق','p:queue')])
 if p.can(a,u,'support'):rows.append([btn('💬 تیکت‌ها','p:tickets')])
 if p.can(a,u,'report'):rows.append([btn('📊 آمار فروش','p:stats')])
 if r=='owner':rows += [[btn('⚙️ مدیریت فروشگاه','c:admin'),btn('💼 امکانات فروش','p:tools')],[btn('🎁 مدیریت تست و ریست سهمیه','c:atrial'),btn('✉️ پیام خصوصی','p:direct_message')],[btn('🎨 تنظیم متن‌ها','p:texts'),btn('↕ چیدمان منو','p:layout')],[btn('👁 پیش‌نمایش فروشگاه','p:preview'),btn('🖼 بنر','p:banner')],[btn('😊 ایموجی‌های دکمه‌ها','p:emojis')],[btn('📣 پیام همگانی','p:broadcast')],[btn('📦 درخواست‌های تمدید/حجم','p:requests')]]
 rows.append([btn('📘 راهنمای مدیر','p:help'),btn('خانه','c:home')])
 a.t.call('sendMessage',chat_id=u,text='🔴 مدیریت RedLineSales\nسطح دسترسی: '+{'owner':'مالک','payment':'پرداخت','support':'پشتیبانی','report':'آمار'}[r],reply_markup=kb(rows))
def customer_wallet(a,u):
 if not (a.s.get('catalog_menu') or {}).get('wallet',{}).get('enabled',True):raise Failure('کیف پول غیرفعال است.')
 rows=a.s.rows('SELECT amount,created FROM rls_ledger WHERE uid=? ORDER BY id DESC LIMIT 8',(u,))
 txt=p.msg(a.s,'wallet_balance',balance=f'{p.funds(a.s,u):,}')+'\n'+'\n'.join(f'{r["amount"]:+,} تومان' for r in rows)
 a.t.call('sendMessage',chat_id=u,text=txt,reply_markup=kb([[btn('➕ شارژ کیف پول','p:topup','success')],[btn('🏷 کد تخفیف','p:coupon')],[btn('خانه','c:home')]]))
def tickets(a,u,staff=False):
 if staff and not p.can(a,u,'support'):raise Failure('دسترسی ندارید.')
 rows=a.s.rows("SELECT * FROM rls_tickets WHERE status='open' "+('' if staff else 'AND uid=? ')+'ORDER BY id DESC LIMIT 40',() if staff else (u,))
 a.t.call('sendMessage',chat_id=u,text='💬 تیکت‌های باز',reply_markup=kb([[btn(f'#{r["id"]} | {r["subject"][:35]}',f'p:ticket:{r["id"]}')] for r in rows]+([] if staff or not store_tools.on(a.s,'support_ticket') else [[btn('➕ تیکت جدید','p:newticket')]])+[[btn('بازگشت','p:admin' if staff else 'c:home')]]))
def view_ticket(a,u,i):
 r=a.s.rows('SELECT * FROM rls_tickets WHERE id=?',(i,))
 if not r or (r[0]['uid']!=u and not p.can(a,u,'support')):raise Failure('دسترسی ندارید.')
 logs=a.s.rows('SELECT uid,body FROM rls_messages WHERE ticket=? ORDER BY id DESC LIMIT 10',(i,))
 text=f'تیکت #{i} | {r[0]["status"]}\n'+'\n\n'.join(('شما/کاربر' if m['uid']==r[0]['uid'] else 'پشتیبانی')+': '+m['body'] for m in reversed(logs))
 rows=[[btn('پاسخ',f'p:reply:{i}'),btn('بستن',f'p:close:{i}')]] if r[0]['status']=='open' else []
 a.t.call('sendMessage',chat_id=u,text=text[:3900],reply_markup=kb(rows))
def order_request(a,u,i,kind):
 o=a.s.find_order(i)
 if o['uid']!=u or o['kind']!='purchase' or o['status']!='fulfilled' or kind not in ('renew','volume'):raise Failure('پنل قابل دسترسی نیست.')
 with a.s.db() as c:
  c.execute('BEGIN IMMEDIATE')
  if c.execute("SELECT 1 FROM rls_service_requests WHERE uid=? AND order_id=? AND kind=? AND status='open'",(u,i,kind)).fetchone():raise Failure('درخواست باز از این نوع دارید.')
  rid=c.execute("INSERT INTO rls_service_requests(uid,order_id,kind,status,created) VALUES(?,?,?,'open',?)",(u,i,kind,p.now())).lastrowid
 a.s.event('support',f'درخواست {kind} #{rid} برای پنل #{i}')
 for adm in recipients(a,'support'):
  try:a.send(adm,f'درخواست {"تمدید" if kind=="renew" else "افزایش حجم"} #{rid} | پنل #{i} | کاربر {u}')
  except Exception:pass
 a.send(u,'درخواست ثبت شد. تا بررسی قیمت و وضعیت پنل، مبلغی از شما کسر نمی‌شود.')
def addon_preview(a,u,i,kind,amount=0):
 spec,base=p.addon_quote(a.s,u,i,kind,amount)
 final,_,_=p.quote_preview(a.s,u,spec,base)
 token=__import__('secrets').token_hex(5)
 a.states[u]=('plus_addon_quote',spec,base,final,token,time.monotonic()+300)
 rows=[]
 if a.s.get('card'):rows.append([btn('پرداخت کارت به کارت','p:addonpay:'+token+':card','success')])
 if a.s.get('live_provision') and p.funds(a.s,u)>=final:rows.append([btn('پرداخت کیف پول','p:addonpay:'+token+':wallet','success')])
 a.t.call('sendMessage',chat_id=u,text=f'{spec["name"]}\nاعتبار افزایشی: {spec["gb"]} گیگ\nمبلغ: {final:,} تومان\nمدت قراردادی یادآوری: {spec["renew_days"]} روز اضافه (بدون تغییر سقف زمانی کاربران)',reply_markup=kb(rows+[ [btn('لغو','c:home')] ]))
def cb(a,q):
 data=q.get('data','')
 if not data.startswith('p:'):return False
 u=q.get('from',{}).get('id'); m=q.get('message',{});chat=m.get('chat',{});priv=chat.get('type')=='private' and chat.get('id')==u
 parts=data.split(':');op=parts[1] if len(parts)>1 else ''
 payment=op in ('approve','reason','reject','back')
 group=chat.get('type')=='supergroup' and chat.get('id')==a.s.get('group') and m.get('message_thread_id')==(a.s.get('topics') or {}).get('receipt') and bool(m.get('message_thread_id'))
 if not u or (not priv and not (payment and group)) or (payment and not p.can(a,u,'payment')) or (a.s.isblocked(u) and not p.owner(a,u)):
  ack(a,q,'دسترسی ندارید.',True);return True
 # Group buttons only act on pending receipt-bearing order. No legacy admin actions in groups.
 try:
  if payment:
   i=p.n(parts[2],1);o=a.s.find_order(i)
   if not eligible(o):change(a,q,status='قبلاً بررسی شده: '+o['status'],o=o);raise Failure('این رسید قبلاً بررسی شده است.')
   if op=='reason':
    change(a,q,[[btn(v,f'p:reject:{i}:{k}','danger')] for k,v in reasons(a.s).items()]+[[btn('↩ بازگشت',f'p:back:{i}')]])
    ack(a,q,'دلیل رد را انتخاب کنید.');return True
   if op=='back':change(a,q,buttons(o)['inline_keyboard']);ack(a,q);return True
   if op=='approve':
    ack(a,q,'در حال بررسی و تحویل…')
    a.approve(i)
    change(a,q,status='✅ تأیید و تحویل شد',o=a.s.find_order(i))
    a.s.event('admin',f'تأیید پرداخت #{i} توسط {u}')
    return True
   reason=reasons(a.s).get(parts[3])
   if not reason:raise Failure('دلیل نامعتبر.')
   with a.s.db() as c:
    c.execute('BEGIN IMMEDIATE')
    if c.execute("UPDATE orders SET status='rejected' WHERE id=? AND status='pending' AND receipt!='' AND kind IN ('purchase','topup')",(i,)).rowcount!=1:raise Failure('وضعیت سفارش تغییر کرده.')
    p.after_transition(c,i,'rejected')
    c.execute('INSERT INTO rls_decisions VALUES(?,?,?,?)',(i,u,reason,p.now()))
   a.s.event('admin',f'رد رسید #{i} توسط {u}: {reason}')
   try:a.send(o['uid'],p.msg(a.s,'rejected',id=i,reason=reason))
   except Exception:a.s.event('error',f'ارسال دلیل رد #{i} ناموفق بود.')
   change(a,q,status='❌ رد شد: '+reason,o=o);ack(a,q,'رد شد.');return True
  ack(a,q)
  if op=='admin':admin(a,u)
  elif op=='queue':queue(a,u)
  elif op=='view':
   if not p.can(a,u,'payment'):raise Failure('دسترسی ندارید.')
   photo(a,u,a.s.find_order(p.n(parts[2],1)))
  elif op in ('delivery','delivery_help'):
   if not store_tools.on(a.s,'redelivery'):raise Failure('این قابلیت خاموش است.')
   import catalog
   catalog.require(a.s,'panels')
   i=p.n(parts[2],1); o=a.s.find_order(i); spec=json.loads(o['spec'])
   if o['uid']!=u or o['kind']!='purchase' or o['status']!='fulfilled' or spec.get('operation') or not o['account']:raise Failure('پنل در دسترس نیست.')
   if op=='delivery':
    url=p.server(a.s,spec.get('server_id',0))['url']
    rows=[[btn('درخواست بازیابی رمز',f'p:delivery_help:{i}')],[btn('پنل‌های من','c:panels')]]
    catalog.inline(a,u,f'اطلاعات پنل سفارش #{i}\nآدرس: {url}\nنام کاربری: {o["account"]}',rows)
   else:
    if not store_tools.on(a.s,'support_ticket'):
     store_tools.support_menu(a,u);return True
    subject=f'درخواست بازیابی رمز پنل سفارش #{i}'
    existing=a.s.rows("SELECT id FROM rls_tickets WHERE uid=? AND subject=? AND status='open'",(u,subject))
    if existing:
     a.send(u,f'درخواست بازیابی رمز قبلاً با تیکت #{existing[0]["id"]} ثبت شده.')
     return True
    tid=p.ticket(a.s,u,subject)
    for recipient in recipients(a,'support'):
     try:a.send(recipient,f'تیکت #{tid} برای بازیابی رمز سفارش #{i}.')
     except Failure:pass
    a.send(u,f'درخواست بازیابی رمز با تیکت #{tid} ثبت شد.')
  elif op=='wallet':customer_wallet(a,u)
  elif op in ('topup','coupon'):
   if op=='topup' and not (a.s.get('catalog_menu') or {}).get('wallet',{}).get('enabled',True):raise Failure('کیف پول غیرفعال است.')
   prior=a.states.get(u) if op=='coupon' else None
   a.states[u]=('plus_'+op,prior,time.monotonic()+300)
   a.send(u,'مبلغ شارژ به تومان را بفرستید.' if op=='topup' else 'کد تخفیف را بفرستید؛ برای حذف کد، - بفرستید.')
  elif op=='tickets':
   if not p.can(a,u,'support'):
    import catalog;catalog.require(a.s,'support')
   tickets(a,u,p.can(a,u,'support'))
  elif op=='newticket':
   import catalog;catalog.require(a.s,'support')
   if not store_tools.on(a.s,'support_ticket'):raise Failure('ساخت تیکت خاموش است.')
   a.states[u]=('plus_ticket',0,time.monotonic()+600);a.send(u,p.msg(a.s,'support_intro'))
  elif op in ('ticket','reply','close'):
   i=p.n(parts[2],1); r=a.s.rows('SELECT * FROM rls_tickets WHERE id=?',(i,))
   if not r or (r[0]['uid']!=u and not p.can(a,u,'support')):raise Failure('دسترسی ندارید.')
   if op=='ticket':view_ticket(a,u,i)
   elif op=='reply':a.states[u]=('plus_ticket',i,time.monotonic()+600);a.send(u,'متن پاسخ را بفرستید.')
   else:
    with a.s.db() as c:c.execute("UPDATE rls_tickets SET status='closed' WHERE id=?",(i,))
    a.send(u,'تیکت بسته شد.')
  elif op=='stats':
   if not p.can(a,u,'report'):raise Failure('دسترسی ندارید.')
   a.send(u,'📊 فروش تحویل‌شده از زمان ارتقا\n'+'\n'.join(f'{label}: {count} سفارش | {total:,} تومان' for label,count,total in p.stats(a.s)))
  elif op=='help':
   if not p.role(a,u):raise Failure('دسترسی ندارید.')
   a.send(u,'راهنما: رسیدها را پس از بررسی واریز بانکی تأیید کنید. رد رسید دلیل دارد. مالک می‌تواند چیدمان و متن‌ها را در همین بخش تنظیم کند. قیمت، سرورها، تخفیف، موجودی و سطح دسترسی در وب‌پنل قرار دارند. /admin دسترسی به مرکز مدیریت.')
  elif op in ('texts','text','layout','layouttext','preview','banner','broadcast','requests','emojis','emoji','move'):
   if not p.owner(a,u):raise Failure('فقط مالک.')
   if op=='texts':
    a.t.call('sendMessage',chat_id=u,text='متن پیام را انتخاب کنید:',reply_markup=kb([[btn(p.TEXT_LABELS.get(k,k),'p:text:'+k)] for k in p.TEXTS]+[[btn('بازگشت','p:admin')]]))
   elif op=='text':
    k=parts[2]
    if k not in p.TEXTS:raise Failure('متن نامعتبر.')
    a.states[u]=('plus_text',k,time.monotonic()+600);a.send(u,'متن جدید را ارسال کنید. متغیرهای داخل آکولاد را نگه دارید:\n'+(a.s.get('rls_texts') or {}).get(k,p.TEXTS[k]))
   elif op=='layout':layout_editor(a,u)
   elif op=='layouttext':
    import catalog
    a.states[u]=('plus_layout',time.monotonic()+600);a.send(u,'کلیدهای هر ردیف را با فاصله و ردیف‌ها را با سطر جدید ارسال کنید:\n'+'\n'.join(' '.join(r) for r in (a.s.get('rls_layout_draft') or p.layouts(a.s,catalog.FEATURES))))
   elif op=='move':
    import catalog
    rows=a.s.get('rls_layout_draft') or p.layouts(a.s,catalog.FEATURES);flat=[k for r in rows for k in r]
    if parts[2] not in flat or parts[3] not in ('up','down'):raise Failure('گزینه نامعتبر.')
    i=flat.index(parts[2]);j=i+(-1 if parts[3]=='up' else 1)
    if 0<=j<len(flat):flat[i],flat[j]=flat[j],flat[i]
    new=[];i=0
    for row in rows:new.append(flat[i:i+len(row)]);i+=len(row)
    a.s.set('rls_layout_draft',new);layout_editor(a,u)
   elif op=='emojis':
    import catalog
    a.t.call('sendMessage',chat_id=u,text='دکمه موردنظر را انتخاب کنید.',reply_markup=kb([[btn(v['label'],'p:emoji:'+k)] for k,v in catalog.menu(a.s).items()]))
   elif op=='emoji':
    import catalog
    k=parts[2]
    if k not in catalog.FEATURES:raise Failure('دکمه نامعتبر.')
    a.states[u]=('plus_emoji',k,time.monotonic()+600);a.send(u,'ایموجی پریمیوم را بفرستید یا شناسه عددی آن را ارسال کنید. برای حذف، - بفرستید.')
   elif op=='preview':
    if not store_tools.on(a.s,'preview'):raise Failure('پیش‌نمایش خاموش است.')
    import catalog
    catalog.home(a,u,preview=True)
   elif op=='banner':a.states[u]=('plus_banner',time.monotonic()+600);a.send(u,'تصویر بنر را ارسال کنید یا - برای حذف.')
   elif op=='broadcast':
    a.t.call('sendMessage',chat_id=u,text='مخاطبان پیام را انتخاب کنید.',reply_markup=kb([[btn(k,'p:audience:'+v)] for k,v in [('همه','all'),('خریداران','buyers'),('بدون خرید','nonbuyers'),('دارای موجودی','wallet')]]))
   else:
    req=a.s.rows("SELECT * FROM rls_service_requests WHERE status='open' ORDER BY id LIMIT 30")
    a.t.call('sendMessage',chat_id=u,text='درخواست‌های تمدید/حجم\n'+'\n'.join(f'#{x["id"]} | {x["kind"]} | پنل {x["order_id"]} | کاربر {x["uid"]}' for x in req),reply_markup=kb([[btn(f'بستن #{r["id"]}',f'p:requestclose:{r["id"]}')] for r in req]))
  elif op=='publishlayout':
   if not p.owner(a,u):raise Failure('فقط مالک.')
   draft=a.s.get('rls_layout_draft')
   if not draft:raise Failure('پیش‌نویس موجود نیست؛ ابتدا یک تغییر انجام دهید.')
   a.s.set('rls_layout',draft);a.s.set('rls_layout_draft',None);a.send(u,'چیدمان منتشر شد.')
  elif op=='tools':
   if not p.owner(a,u):raise Failure('فقط مالک.')
   a.t.call('sendMessage',chat_id=u,text='💼 تنظیمات کسب‌وکار',reply_markup=kb([[btn(label,'p:wizard:'+k)] for k,label in [('coupon','🏷 کد تخفیف'),('wallet','💳 تغییر موجودی'),('price','💰 تعرفه اختصاصی'),('referral','🎁 نرخ پورسانت'),('role','👥 سطح دسترسی'),('channel','🔒 عضویت اجباری'),('backup','💾 بکاپ')]]+[[btn('بازگشت','p:admin')]]))
  elif op=='wizard':
   if not p.owner(a,u) or parts[2] not in WIZARDS:raise Failure('دسترسی ندارید.')
   key=parts[2];fields=WIZARDS[key][1]
   if fields:a.states[u]=('plus_wizard',key,{},0,time.monotonic()+600);a.send(u,fields[0][1]+' را ارسال کنید.')
   else:wizard_confirm(a,u,key,{})
  elif op=='wizardconfirm':
   if not p.owner(a,u):raise Failure('فقط مالک.')
   st=a.states.pop(u,None)
   if not st or st[0]!='plus_wizard_confirm' or st[-1]<time.monotonic() or st[3]!=parts[2]:raise Failure('عملیات منقضی شده.')
   key,d=st[1],st[2]
   if key=='channel':
    from app import validate_setting
    a.s.set('channel',validate_setting('channel',d['channel']))
   else:
    import plus_web
    plus_web.action(WIZARDS[key][0],a.s,a,d,{})
   a.s.event('admin',f'تنظیمات تلگرام: {key} توسط {u}');a.send(u,'✅ تنظیمات ذخیره شد.')
  elif op=='requestclose':
   if not p.owner(a,u):raise Failure('فقط مالک.')
   with a.s.db() as c:c.execute("UPDATE rls_service_requests SET status='closed' WHERE id=?",(p.n(parts[2],1),))
   a.send(u,'درخواست بسته شد.')
  elif op=='audience':
   if not p.owner(a,u):raise Failure('فقط مالک.')
   a.states[u]=('plus_broadcast',parts[2],time.monotonic()+600);a.send(u,'متن پیام را ارسال کنید؛ سپس پیش‌نمایش و تأیید.')
  elif op=='broadcastconfirm':
   if not p.owner(a,u):raise Failure('فقط مالک.')
   st=a.states.pop(u,None)
   if not st or st[0]!='plus_broadcast_confirm' or st[-1]<time.monotonic() or st[3]!=parts[2]:raise Failure('پیش‌نمایش منقضی شده.')
   a.send(u,f'پیام همگانی #{p.campaign(a.s,st[2],st[1])} در صف قرار گرفت.')
  elif op=='direct_message':
   if not p.owner(a,u):raise Failure('فقط مالک می‌تواند پیام خصوصی بفرستد.')
   a.states[u]=('plus_direct_recipient',time.monotonic()+300)
   a.send(u,'آیدی عددی دریافت‌کننده را بفرستید. کاربر باید قبلاً ربات را Start کرده باشد. برای لغو /cancel را بزنید.')
  elif op=='direct_confirm':
   if not p.owner(a,u):raise Failure('فقط مالک می‌تواند پیام خصوصی بفرستد.')
   st=a.states.get(u)
   if not st or st[0]!='plus_direct_confirm' or st[-1]<time.monotonic() or st[3]!=parts[2]:raise Failure('پیش‌نمایش قدیمی است یا منقضی شده.')
   target=st[1]
   if not a.s.rows('SELECT uid FROM catalog_seen WHERE uid=?',(target,)):raise Failure('مخاطب در فهرست کاربران فعال‌شده نیست.')
   a.states.pop(u,None)
   try:a.t.call('sendMessage',chat_id=target,text=st[2])
   except Failure as exc:
    a.s.event('admin',f'ارسال پیام خصوصی به {target} تأیید نشد.')
    raise Failure('ارسال تأیید نشد. پیام را قبل از تلاش دوباره بررسی کنید. '+str(exc)) from None
   a.s.event('admin',f'پیام خصوصی از مدیر {u} به کاربر {target} ارسال شد.')
   a.send(u,f'پیام به {target} ارسال شد.')
  elif op=='service':
   import catalog;catalog.require(a.s,'panels');a.membership(u);i=p.n(parts[2],1);kind=parts[3]
   try:
    if kind=='renew':addon_preview(a,u,i,kind)
    elif kind=='volume':
     p.addon_quote(a.s,u,i,kind,1);a.states[u]=('plus_volume',i,time.monotonic()+600);a.send(u,'حجم افزایشی (گیگ) را ارسال کنید.')
    else:raise Failure('نوع عملیات نامعتبر.')
   except Failure:order_request(a,u,i,kind)
  elif op=='addonpay':
   a.membership(u);st=a.states.get(u)
   if not st or st[0]!='plus_addon_quote' or st[-1]<time.monotonic() or st[4]!=parts[2]:raise Failure('پیش‌فاکتور منقضی شده.')
   wallet=parts[3]=='wallet'
   if not wallet and (parts[3]!='card' or not a.s.get('card')):raise Failure('پرداخت غیرمجاز.')
   if wallet and not (a.s.get('catalog_menu') or {}).get('wallet',{}).get('enabled',True):raise Failure('کیف پول غیرفعال است.')
   i=a.s.order(u,'purchase',st[1],st[2],wallet=wallet,expected=st[3]);a.states.pop(u,None)
   if wallet:a.send(u,p.msg(a.s,'wallet_order',id=i))
   else:a.order_prompt(u,i)
  elif op=='cancelorder':
   i=p.n(parts[2],1);o=a.s.find_order(i)
   if o['uid']!=u or o['status']!='awaiting_receipt':raise Failure('قابل لغو نیست.')
   a.s.transition(i,'awaiting_receipt','rejected');a.send(u,'سفارش لغو شد.')
  else:raise Failure('گزینه نامعتبر.')
 except Failure as e:
  if payment:
   ack(a,q,str(e),True)
   if op=='approve':
    try:a.send(u,'نتیجه رسید: '+str(e))
    except Exception:pass
  else:a.send(u,str(e))
 except Exception as exc:
  a.s.event('error',f'خطا در عملیات مدیریتی تلگرام {op[:32]}')
  print(f'Telegram callback error: {op[:32]!r} {type(exc).__name__}',flush=True)
  ack(a,q,'خطا؛ قبل از تکرار وضعیت را بررسی کنید.',True)
 return True
def text(a,u,t,photo_data=None):
 if t=='/admin' and p.role(a,u) and not photo_data:admin(a,u);return True
 if t in ('/wallet','/tickets') and not photo_data:
  if t=='/wallet':customer_wallet(a,u)
  else:
   import catalog
   if not p.can(a,u,'support'):catalog.require(a.s,'support')
   tickets(a,u,p.can(a,u,'support'))
  return True
 st=a.states.get(u)
 if not st or not isinstance(st[0],str) or not st[0].startswith('plus_'):return False
 if t in ('/start','/cancel'):a.states.pop(u,None);return False
 if st[-1]<time.monotonic():a.states.pop(u,None);raise Failure('زمان عملیات تمام شد.')
 op=st[0]
 if op in ('plus_broadcast_confirm','plus_addon_quote','plus_wizard_confirm','plus_direct_confirm'):return False
 if op in ('plus_direct_recipient','plus_direct_body'):
  if not p.owner(a,u):a.states.pop(u,None);raise Failure('فقط مالک می‌تواند پیام خصوصی بفرستد.')
  if photo_data:raise Failure('فقط پیام متنی بفرستید.')
  if op=='plus_direct_recipient':
   target=p.n(t,1,10**14)
   if not a.s.rows('SELECT uid FROM catalog_seen WHERE uid=?',(target,)):raise Failure('ابتدا کاربر باید در ربات Start بزند.')
   a.states[u]=('plus_direct_body',target,time.monotonic()+300)
   a.send(u,f'متن پیام برای کاربر {target} را بفرستید.')
   return True
  body=t.strip()
  if not 1<=len(body)<=3000:raise Failure('متن پیام باید ۱ تا ۳۰۰۰ نویسه باشد.')
  token=secrets.token_hex(6)
  a.states[u]=('plus_direct_confirm',st[1],body,token,time.monotonic()+300)
  a.t.call('sendMessage',chat_id=u,text=f'پیش‌نمایش پیام برای {st[1]}:\n\n'+body,
           reply_markup=kb([[btn('تأیید ارسال','p:direct_confirm:'+token,'success'),btn('لغو','p:admin')]]))
  return True
 a.states.pop(u,None)
 if op=='plus_topup':
  a.membership(u)
  if not a.s.get('card'):raise Failure('شارژ بانکی تنظیم نشده.')
  a.order_prompt(u,p.topup(a.s,u,t))
 elif op=='plus_volume':addon_preview(a,u,st[1],'volume',p.n(t,1,10**6))
 elif op=='plus_coupon':
  p.coupon_set(a.s,u,t);prior=st[1]
  if prior and prior[0]=='catalog_quote':
   import catalog;catalog.show_quote(a,u,prior[1],prior[2],prior[3])
  else:a.send(u,'کد تخفیف ذخیره شد؛ خرید را دوباره انتخاب کنید.')
 elif op=='plus_ticket':
  i=st[1];r=a.s.rows('SELECT * FROM rls_tickets WHERE id=?',(i,)) if i else []
  if not i and not store_tools.on(a.s,'support_ticket'):raise Failure('ساخت تیکت خاموش است.')
  customer=r[0]['uid'] if r else u
  if customer!=u and not p.can(a,u,'support'):raise Failure('دسترسی ندارید.')
  i=p.ticket(a.s,customer,t,i,u)
  if customer==u:
   for adm in recipients(a,'support'):
    try:a.send(adm,f'پیام جدید تیکت #{i}. /admin ← تیکت‌ها')
    except Exception:pass
  else:
   try:a.send(customer,f'پاسخ پشتیبانی تیکت #{i}:\n'+t[:3000])
   except Exception:pass
  a.send(u,p.msg(a.s,'ticket_saved'))
 else:
  if not p.owner(a,u):raise Failure('فقط مالک.')
  if op=='plus_wizard':
   key,values,index=st[1],dict(st[2]),st[3];fields=WIZARDS[key][1];field=fields[index][0];values[field]='' if t=='-' and field in ('end','channel') else t
   index+=1
   if index<len(fields):a.states[u]=('plus_wizard',key,values,index,time.monotonic()+600);a.send(u,fields[index][1]+' را ارسال کنید.')
   else:wizard_confirm(a,u,key,values)
  elif op=='plus_text':
   k=st[1];texts=a.s.get('rls_texts') or {};texts[k]=p.template(k,t);a.s.set('rls_texts',texts);
   if k=='welcome':a.s.set('welcome',texts[k])
   a.send(u,'متن ذخیره شد.')
  elif op=='plus_layout':
   import catalog
   a.s.set('rls_layout_draft',p.validate_layout(t,catalog.FEATURES)); catalog.home(a,u,preview=True);a.t.call('sendMessage',chat_id=u,text='چیدمان هنوز منتشر نشده.',reply_markup=kb([[btn('انتشار','p:publishlayout','success'),btn('بازگشت','p:admin')]]))
  elif op=='plus_emoji':
   icons=a.s.get('rls_emojis') or {}
   if t=='-':icons.pop(st[1],None)
   elif re.fullmatch(r'[0-9]{5,24}',t):icons[st[1]]=t
   else:raise Failure('شناسه ایموجی معتبر نیست.')
   a.s.set('rls_emojis',icons);a.send(u,'ایموجی ذخیره شد.')
  elif op=='plus_banner':
   if photo_data:a.s.set('rls_banner',photo_data[-1]['file_id'])
   elif t=='-':a.s.set('rls_banner','')
   else:raise Failure('یک تصویر لازم است.')
   a.send(u,'بنر ذخیره شد.')
  elif op=='plus_broadcast':
   token=__import__('secrets').token_hex(5);a.states[u]=('plus_broadcast_confirm',st[1],t[:3900],token,time.monotonic()+180)
   a.t.call('sendMessage',chat_id=u,text='پیش‌نمایش پیام:\n'+t[:3500],reply_markup=kb([[btn('تأیید ارسال','p:broadcastconfirm:'+token,'success'),btn('لغو','p:admin')]]))
  else:raise Failure('عملیات نامعتبر.')
 return True

def wizard_confirm(a,u,key,values):
 import secrets
 values={**values,'confirm':'1'}
 if key=='wallet':values['token']=secrets.token_hex(16)
 token=secrets.token_hex(5);a.states[u]=('plus_wizard_confirm',key,values,token,time.monotonic()+180)
 details='\n'.join(f'{label}: {values.get(field,"")}' for field,label in WIZARDS[key][1])
 a.t.call('sendMessage',chat_id=u,text='تأیید نهایی تنظیمات:\n'+details,reply_markup=kb([[btn('تأیید','p:wizardconfirm:'+token,'success'),btn('لغو','p:admin')]]))
