"""Owner settings and reviewed bulk operations, behind the regular web auth and CSRF."""
import json
import re
import time

import sales_plus
import store_tools as tools
from catalog import Catalog
from catalog_web import e, hidden, inp, section, select, toggle
from panel_adapter import Failure

PATH = '/store-tools'
LABELS = {'burst':'تعداد مجاز پشت‌سرهم','window':'پنجره ضداسپم (ثانیه)','cooldown':'مسدودی موقت (ثانیه)','probe_interval':'فاصله بررسی وضعیت پنل (ثانیه)',
          'receipt_alert':'علامت رسید دیرشده بعد از (دقیقه)','payg_min':'حداقل پرداخت (تومان)',
          'payg_max':'حداکثر پرداخت (تومان، ۰ بدون سقف)'}


def confirm(message):
    return '<label class="check"><input type="checkbox" name="confirm" value="1" required>'+e(message)+'</label>'


def require_confirmation(data):
    if data.get('confirm') != '1':
        raise Failure('تأیید عملیات لازم است.')


def render(store, service, form):
    cfg = tools.settings(store)
    toggles = ''.join(toggle(k,label,cfg[k]) for k,(label,_) in tools.FEATURES.items())
    limits = ''.join(inp(k,LABELS[k],cfg[k],'number',f'min="{bounds[0]}" max="{bounds[1]}" required')
                     for k,bounds in tools.LIMITS.items())
    servers = sales_plus.servers(store)
    server_help = ' / '.join(str(s['id'])+' = '+s['name'] for s in servers)
    extra = (inp('pause_message','پیام زمان توقف خرید',cfg['pause_message'],extra='maxlength="300"')
             +inp('support','لینک مستقیم پشتیبانی (اختیاری)',store.get('support') or '')
             +inp('servers','شناسه سرورهای متوقف، با فاصله',' '.join(map(str,cfg['servers'])))
             +inp('monitored_servers','شناسه سرورهای تحت بررسی خودکار، با فاصله',' '.join(map(str,cfg['monitored_servers'])))
             +f'<p>{e(server_help)}</p>')
    out = section('امکانات فروشگاه',form('tools_settings','<div class="fields">'+toggles+limits+extra+'</div>','ذخیره امکانات'))
    exempt = store.rows('SELECT uid,expires FROM rls_spam_exempt WHERE expires=0 OR expires>? ORDER BY uid',(int(time.time()),))
    current = ''.join(
        form('spam_remove',hidden('uid',row['uid'])+f'<p>{row["uid"]} · '+(time.strftime('%Y-%m-%d %H:%M',time.localtime(row['expires'])) if row['expires'] else 'دائمی')+'</p>','لغو معافیت')
        for row in exempt)
    out += section('معافیت ضداسپم',form('spam_set',inp('uid','آیدی عددی تلگرام','','number','min="1" required')
                   +select('hours','مدت معافیت',[(1,'۱ ساعت'),(24,'۲۴ ساعت'),(0,'دائمی')],24),'ثبت معافیت')+current,
                   'مالک و مدیران دارای نقش همیشه معاف هستند.')
    out += section('ورود گروهی دسته‌ها و تعرفه‌ها',form('tariffs_preview',
        '<label>فهرست تعرفه‌های خودتان (JSON)<textarea name="catalog" dir="ltr" rows="9" maxlength="85000" required></textarea></label>',
        'پیش‌نمایش ورود'), 'قالب ابتدا به شکل پیش‌نویس وارد می‌شود. در مرحله بعد، یک‌جا کانفیگ‌های هر دسته را انتخاب کنید.')
    cat = Catalog(store)
    products = cat.products()
    options = '<div class="config-grid">'+''.join(
        f'<label class="check"><input type="checkbox" name="product" value="{item["id"]}">{e(item["category_name"])} · {e(item["name"])}</label>'
        for item in products)+'</div>'
    if products:
        controls = options+select('server','سرور مقصد',[(x['id'],x['name']) for x in servers],0)
        out += section('اتصال گروهی تعرفه‌ها به کانفیگ',form('bulk_configs',controls,'انتخاب کانفیگ‌ها'),
                       'برای تعرفه‌های مستقیم و مستقیم + تانل، این کار را جداگانه انجام دهید.')
    if cfg['preview']:
        _, menu, categories, visible = tools.storefront_preview(store)
        graph = ''.join(f'<p>{e(categories[item["category"]]["name"])} · <b>{e(item["name"])}</b> · '
                        + (f'{item["fixed_price"]:,} تومان' if item['fixed_price'] else f'هر گیگ {item["gb_rate"]:,} تومان' if item['gb_rate'] else f'هر کاربر {item["user_rate"]:,} تومان')+'</p>' for item in visible)
        out += section('پیش‌نمایش مشتری','<p>'+e(' | '.join(k['label'] for k in menu.values() if k['enabled']))+'</p>'+(graph or '<p>تعرفه‌ای برای نمایش در دسترس نیست.</p>'))
    if cfg['links'] and products:
        out+=section('لینک مستقیم تعرفه',form('make_plan_link',select('product_id','تعرفه',[(x['id'],x['name']) for x in products],products[0]['id'])
                    +inp('campaign','نام کانال یا کمپین به لاتین','main',extra='maxlength="24" required'),'ساخت لینک'))
    if cfg['attribution']:
        visits=store.rows('SELECT campaign,count(*) visits FROM rls_link_visits GROUP BY campaign ORDER BY campaign')
        counts={x['campaign']:x['sales'] for x in store.rows("SELECT src.campaign,count(*) sales FROM rls_order_sources src JOIN orders o ON o.id=src.order_id WHERE o.status='fulfilled' GROUP BY src.campaign")}
        out+=section('ورودی و فروش از لینک‌ها',''.join(f'<p>{e(x["campaign"])} · {x["visits"]} ورودی · {counts.get(x["campaign"],0)} خرید تحویل‌شده</p>' for x in visits) or '<p>ورودی ثبت نشده است.</p>',
                     'آخرین ورود از لینک همان تعرفه تا هفت روز برای انتساب خرید در نظر گرفته می‌شود.')
    return out


def action(key, store, service, data, values, form):
    """Return a review page for multi-step actions, True for completed changes."""
    if key=='tools_settings':
        tools.settings_save(store,data)
        return True
    if key in ('spam_set','spam_remove'):
        tools.exemption(store,data['uid'],data.get('hours',0),remove=key=='spam_remove')
        return True
    if key in ('tariffs_preview','tariffs_apply'):
        raw=data.get('catalog','')
        if len(raw)>85000:raise Failure('فهرست تعرفه‌ها بیش از حد بزرگ است.')
        items=tools.get_import(raw)
        if key=='tariffs_preview':
            rows=''.join(f'<p>{e(x["category"])} / {e(x["subcategory"])} · {e(x["name"])} · '+(f'{x["price"]:,} تومان' if x['price'] else f'هر گیگ {x["rate"]:,} تومان')+'</p>' for x in items)
            return section('پیش‌نمایش '+str(len(items))+' تعرفه',rows+form('tariffs_apply',hidden('catalog',raw)+confirm('افزودن تعرفه‌های جدید به صورت پیش‌نویس'),'اعمال تعرفه‌ها'),
                           'تعرفه‌های هم‌نامِ موجود و تنظیمات آن‌ها حفظ می‌شوند.')
        require_confirmation(data)
        created,skipped=tools.import_catalog(store,items)
        return section('ورود تعرفه‌ها',f'<p>{created} پیش‌نویس تازه، {skipped} تعرفهٔ موجود.</p><a href="{PATH}">ادامه و انتخاب گروهی کانفیگ</a>')
    if key in ('bulk_configs','bulk_bind'):
        catalog=Catalog(store)
        ids=list(dict.fromkeys(tools.number(i,1) for i in values.get('product',[])))
        if not ids or len(ids)>300:raise Failure('۱ تا ۳۰۰ تعرفه انتخاب کنید.')
        available_products={item['id']:item for item in catalog.products()}
        if not set(ids)<=set(available_products):raise Failure('یکی از تعرفه‌ها دیگر در دسترس نیست.')
        server=tools.number(data['server'],0,10**9)
        sales_plus.server(store,server)
        options=service.bridge.configs(server) if server else service.bridge.configs()
        allowed={str(i) for i,_ in options}
        if key=='bulk_configs':
            checks=''.join(f'<label class="check"><input type="checkbox" name="inbounds" value="{e(i)}">{e(n)} · {e(i)}</label>' for i,n in options)
            body=hidden('server',server)+''.join(hidden('product',i) for i in ids)+checks
            body+=toggle('publish','فعال کردن هم‌زمان فروش محصول',False)+confirm('سرور و کانفیگ‌ها برای همهٔ تعرفه‌های انتخاب‌شده ذخیره شوند')
            return section('کنترل کانفیگ برای '+str(len(ids))+' تعرفه',form('bulk_bind',body,'ذخیره گروهی'))
        require_confirmation(data)
        chosen=list(dict.fromkeys(values.get('inbounds',[])))
        if not chosen or len(chosen)>200 or not set(chosen)<=allowed:raise Failure('کانفیگ معتبر انتخاب کنید.')
        publish=tools.number(data.get('publish',0),0,1)
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for i in ids:
                row=db.execute("""SELECT p.data,c.active AND coalesce(parent.active,1) AS visible_category
                    FROM products p JOIN categories c ON c.id=p.category
                    LEFT JOIN categories parent ON parent.id=c.parent_id
                    WHERE p.id=? AND p.archived=0 AND c.archived=0 AND coalesce(parent.archived,0)=0""",(i,)).fetchone()
                if not row:raise Failure('تعرفه یا دسته در دسترس نیست.')
                if publish and not row['visible_category']:
                    raise Failure('برای انتشار محصول ابتدا دسته و دستهٔ بالادست آن را فعال کنید.')
                payload=json.loads(row['data'])
                if publish and not any(payload.get(k) for k in ('fixed_price','gb_rate','user_rate','trial_enabled','config_trial_enabled')):
                    raise Failure('یکی از تعرفه‌ها قیمت یا روش فروش فعال ندارد.')
                payload.update(inbounds=chosen,server_id=server)
                if publish:payload['active']=True
                db.execute('UPDATE products SET data=? WHERE id=?',(json.dumps(payload,ensure_ascii=False),i))
        return True
    if key=='make_plan_link':
        if not tools.on(store,'links'):raise Failure('لینک مستقیم خاموش است.')
        item=Catalog(store).product(data['product_id'],True)
        campaign=data['campaign'].strip()
        if not re.fullmatch(r'[A-Za-z0-9-]{1,24}',campaign):raise Failure('نام کمپین باید لاتین باشد.')
        bot=service.t.call('getMe')['username']
        url=f'https://t.me/{bot}?start=plan_{item["id"]}_{campaign}'
        return section('لینک مستقیم محصول',f'<p dir="ltr"><a href="{e(url)}">{e(url)}</a></p>')
    if key in ('review_lookup','review_finish'):
        i=tools.number(data['id'],1)
        order=service.find_review_account(i)
        if key=='review_lookup':
            return section('نتیجهٔ بررسی سفارش',f'<p>نمایندهٔ سفارش #{i} با نام {e(service.bridge.account_name(order))} در پنل تأیید شد.</p>'
                           +form('review_finish',hidden('id',i)+confirm('ثبت تحویل و ارسال نام کاربری به مشتری'),'ثبت تحویل'))
        require_confirmation(data)
        service.finish_review(order)
        return True
    return False
