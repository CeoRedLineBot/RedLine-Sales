"""Owner-controlled storefront features and catalogue imports."""
import json
import re
import time
from urllib.parse import urlsplit

from panel_adapter import Failure, numeric

FEATURES = {
    'archive': ('بایگانی دسته و محصول', True),
    'subcategories': ('نمایش زیردسته‌ها', True),
    'antispam': ('ضداسپم تلگرام', True),
    'copy': ('تکثیر محصول', True),
    'product_search': ('جست‌وجوی محصولات در وب‌پنل', True),
    'open_counts': ('تعداد سفارش‌های باز کنار هر محصول', True),
    'receipt_age': ('مرتب‌سازی و زمان انتظار رسیدها', True),
    'preview': ('پیش‌نمایش فروشگاه', True),
    'pause': ('توقف خرید و تست جدید', False),
    'links': ('لینک مستقیم محصولات', True),
    'reconcile': ('بررسی سفارش گیرکرده', True),
    'redelivery': ('نمایش دوباره اطلاعات پنل مشتری', True),
    'duplicate_receipts': ('هشدار رسید تکراری', True),
    'server_pause': ('امکان توقف فروش روی سرور انتخابی', True),
    'server_auto': ('توقف و برگشت خودکار فروش بر اساس سلامت پنل', False),
    'attribution': ('آمار ورودی و فروش از لینک‌ها', True),
    'support_ticket': ('تیکت در ربات', True),
    'support_direct': ('پیام مستقیم به پشتیبانی', True),
    'payg': ('خرید اعتبار Pay As You Go', True),
}
DEFAULT = {
    'burst': 4, 'window': 1, 'cooldown': 5, 'receipt_alert': 15,
    'payg_min': 50000, 'payg_max': 0, 'servers': [], 'monitored_servers': [], 'probe_interval': 60,
    'pause_message': 'فروش موقتاً متوقف است. سفارش‌های قبلی قابل پیگیری هستند.',
}
LIMITS = {'burst': (1, 25), 'window': (1, 10), 'cooldown': (1, 120), 'receipt_alert': (1, 1440),'probe_interval':(30,900),
          'payg_min': (1, 10**12), 'payg_max': (0, 10**12)}


def number(value, lower=0, upper=10**12):
    return int(numeric(str(value), lower, upper))


def schema(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS rls_spam_exempt(uid INTEGER PRIMARY KEY, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS rls_receipt_images(order_id INTEGER PRIMARY KEY, image_key TEXT NOT NULL, received INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS rls_receipt_image_key ON rls_receipt_images(image_key);
    CREATE TABLE IF NOT EXISTS rls_link_visits(uid INTEGER, product_id INTEGER, campaign TEXT, entered INTEGER,
      PRIMARY KEY(uid,product_id,campaign));
    CREATE TABLE IF NOT EXISTS rls_order_sources(order_id INTEGER PRIMARY KEY, product_id INTEGER, campaign TEXT);
    ''')


def settings(store):
    cfg={**DEFAULT, **{key: default for key, (_, default) in FEATURES.items()}, **(store.get('store_tools') or {})}
    if cfg['server_auto']:
        monitored=set(cfg['monitored_servers'])
        cfg['auto_paused']=[i for i in (store.get('store_unhealthy_servers') or []) if i in monitored]
    return cfg


def on(store, key):
    return settings(store)[key]


def switch_feature(store, key, value):
    if key not in FEATURES:
        raise Failure('قابلیت نامعتبر است.')
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("SELECT v FROM settings WHERE k='store_tools'").fetchone()
        saved=json.loads(row[0]) if row else {}
        saved[key]=bool(number(value,0,1))
        db.execute("INSERT INTO settings VALUES('store_tools',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",(json.dumps(saved),))


def settings_save(store, data):
    proposal = {key: bool(number(data[key],0,1)) for key in FEATURES}
    proposal.update({key: number(data[key], *bounds) for key, bounds in LIMITS.items()})
    if proposal['payg_max'] and proposal['payg_max'] < proposal['payg_min']:
        raise Failure('حداکثر پرداخت باید حداقل به‌اندازهٔ حداقل پرداخت باشد.')
    proposal['pause_message'] = str(data['pause_message']).strip()[:300] or DEFAULT['pause_message']
    import sales_plus
    available = {row['id'] for row in sales_plus.servers(store)}
    for key in ('servers','monitored_servers'):
        proposal[key]=sorted({number(n,0,10**9) for n in str(data.get(key,'')).replace(',', ' ').split()})
        if not set(proposal[key]) <= available:raise Failure('شناسهٔ سرور نامعتبر است.')
    support = str(data.get('support', '')).strip()
    if support and not re.fullmatch(r'https://t\.me/[A-Za-z0-9_]{5,32}',support):
        raise Failure('آدرس پشتیبانی باید لینک عمومی تلگرام باشد.')
    with store.db() as db:
        db.executemany('INSERT INTO settings VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v',
                       [('store_tools',json.dumps(proposal)),('support',json.dumps(support))])


def check_sale(store, server_id, mode):
    cfg = settings(store)
    if cfg['pause']:
        raise Failure(cfg['pause_message'])
    if server_paused(cfg,server_id):
        raise Failure('فروش و تست این سرور موقتاً متوقف است.')


def server_paused(cfg, server_id):
    return (cfg['server_pause'] and server_id in cfg['servers']) or server_id in cfg.get('auto_paused',[])


def probe_servers(service):
    """Two failed read-only checks pause a selected server. One success recovers it."""
    failures={}
    previous=set()
    while True:
        interval=60
        try:
            cfg=settings(service.s); interval=cfg['probe_interval']
            monitored=set(cfg['monitored_servers']) if cfg['server_auto'] else set()
            unhealthy=set(cfg.get('auto_paused',[])) & monitored
            for server_id in monitored:
                try:
                    result=service.bridge.configs(server_id) if server_id else service.bridge.configs()
                    if not result:raise Failure('کانفیگ قابل فروش پیدا نشد.')
                    failures.pop(server_id,None); unhealthy.discard(server_id)
                except Exception:
                    failures[server_id]=failures.get(server_id,0)+1
                    if failures[server_id]>=2:unhealthy.add(server_id)
            for server_id in set(failures)-monitored:del failures[server_id]
            if unhealthy!=previous or set(service.s.get('store_unhealthy_servers') or [])!=unhealthy:
                service.s.set('store_unhealthy_servers',sorted(unhealthy))
            previous=unhealthy
        except Exception:
            pass
        time.sleep(interval)


def is_payg(product):
    return bool(product.get('payg'))


def check_payg(store, price):
    cfg = settings(store)
    if not cfg['payg']:
        raise Failure('خرید اعتبار Pay As You Go خاموش است.')
    if price < cfg['payg_min'] or (cfg['payg_max'] and price > cfg['payg_max']):
        bounds = f'{cfg["payg_min"]:,} تا {cfg["payg_max"]:,}' if cfg['payg_max'] else f'حداقل {cfg["payg_min"]:,}'
        raise Failure(f'مبلغ این خرید باید {bounds} تومان باشد.')


def exemption(store, uid, hours, remove=False):
    uid = number(uid, 1, 10**14)
    with store.db() as db:
        if remove:
            db.execute('DELETE FROM rls_spam_exempt WHERE uid=?', (uid,))
        else:
            hours = number(hours,0,8760)
            expiry = int(time.time())+hours*3600 if hours else 0
            db.execute('INSERT INTO rls_spam_exempt VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET expires=excluded.expires',(uid,expiry))


class SpamGate:
    """Local, bounded lockouts. Repeated attempts never extend a lockout."""
    def __init__(self):
        self.buckets = {}
        self.next_cleanup = 0
        self.refresh = 0
        self.cfg = None

    def check(self, service, uid, now=None):
        if uid in service.admins:
            return 'allow', 0
        now = time.monotonic() if now is None else now
        if self.cfg is None or now >= self.refresh:
            new = settings(service.s)
            if self.cfg and any(new[k]!=self.cfg[k] for k in ('antispam','burst','window','cooldown')):
                self.buckets.clear()
            self.cfg, self.refresh = new, now + 1
        cfg = self.cfg
        if not cfg['antispam']:
            return 'allow', 0
        if now >= self.next_cleanup:
            self.buckets = {u:b for u,b in self.buckets.items() if b[0]>now or (b[1] and b[1][-1]>now-cfg['window'])}
            self.next_cleanup = now + 10
        until, recent = self.buckets.get(uid, (0, ()))
        recent = tuple(t for t in recent if t > now-cfg['window'])
        if until > now or len(recent) >= cfg['burst']:
            exempt = service.s.rows('SELECT uid FROM rls_roles WHERE uid=? UNION SELECT uid FROM rls_spam_exempt WHERE uid=? AND (expires=0 OR expires>?)',
                                    (uid,uid,int(time.time())))
            if exempt:
                self.buckets.pop(uid,None)
                return 'allow', 0
            if until > now:
                return 'blocked', 0
            self.buckets[uid] = (now+cfg['cooldown'], ())
            return 'warn', cfg['cooldown']
        if len(self.buckets) >= 50000 and uid not in self.buckets:
            self.buckets.pop(next(iter(self.buckets)))
        self.buckets[uid] = (0, recent+(now,))
        return 'allow', 0


def support_menu(service, uid):
    import catalog
    cfg = settings(service.s)
    rows = []
    if cfg['support_ticket']:
        rows.append([catalog.button('ثبت یا پیگیری تیکت','p:tickets')])
    if cfg['support_direct']:
        url = service.s.get('support') or ''
        if re.fullmatch(r'https://t\.me/[A-Za-z0-9_]{5,32}',url):
            rows.append([{'text':'پیام مستقیم به @'+urlsplit(url).path[1:], 'url':url}])
    catalog.inline(service,uid,'روش تماس با پشتیبانی را انتخاب کنید.' if rows else 'پشتیبانی فعلاً در دسترس نیست.',rows+[catalog.back()])


def get_import(raw):
    import catalog
    try:
        items = json.loads(raw)
    except (ValueError,TypeError):
        raise Failure('قالب JSON معتبر نیست.') from None
    if not isinstance(items,list) or not 1<=len(items)<=300:
        raise Failure('قالب باید ۱ تا ۳۰۰ تعرفه داشته باشد.')
    result = []
    seen = set()
    for row in items:
        if not isinstance(row,dict):
            raise Failure('هر تعرفه باید یک سطر JSON باشد.')
        cat = catalog.name(row.get('category',''))
        sub = catalog.name(row['subcategory']) if row.get('subcategory') else ''
        label = catalog.name(row.get('name',''))
        key = (cat,sub,label)
        if key in seen or cat == sub:
            raise Failure('نام دسته یا تعرفه تکراری است.')
        seen.add(key)
        route = row.get('route','direct')
        if route not in ('direct','mixed'):
            raise Failure('مسیر تعرفه باید direct یا mixed باشد.')
        gb, users = number(row.get('gb',0),0,10**6), number(row.get('users',0),0,10**6)
        price, rate = number(row.get('price',0)), number(row.get('gb_rate',0),0,10**9)
        if (bool(price)==bool(rate)) or (price and not (gb or users)):
            raise Failure('تعرفه باید قیمت ثابت و سقف مشخص، یا نرخ هر گیگ داشته باشد.')
        description = str(row.get('description','')).strip()[:1000]
        result.append(dict(category=cat,subcategory=sub,name=label,route=route,gb=gb,users=users,price=price,rate=rate,description=description))
    return result


def import_catalog(store, items, bindings=None):
    """Import atomically. Existing catalogue entries are left as the owner configured them."""
    from catalog import DEFAULT_PRODUCT
    bindings = bindings or {}
    created = skipped = 0
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        def category(title,parent=None):
            old = db.execute('SELECT id,parent_id,archived FROM categories WHERE name=?',(title,)).fetchone()
            if old:
                if old['parent_id'] != parent or old['archived']:
                    raise Failure(f'دستهٔ موجود یا بایگانی‌شده با قالب سازگار نیست: {title}')
                return old['id']
            return db.execute('INSERT INTO categories(name,active,parent_id) VALUES(?,1,?)',(title,parent)).lastrowid
        for row in items:
            parent = category(row['category'])
            leaf = category(row['subcategory'],parent) if row['subcategory'] else parent
            if db.execute('SELECT 1 FROM products WHERE category=? AND name=?',(leaf,row['name'])).fetchone():
                skipped += 1
                continue
            server, ids = bindings.get(row['route'],(0,[]))
            label = row['description'] or f'اعتبار: {row["gb"] or "نامحدود"} | سقف کاربران: {row["users"] or "نامحدود"}'
            payload = {**DEFAULT_PRODUCT,'fixed_gb':row['gb'],'fixed_users':row['users'],'fixed_price':row['price'],
                       'gb_rate':row['rate'],'gb_min':1,'payg':bool(row['rate']),'days':0,'devices':0,
                       'description':label,'server_id':server,'inbounds':ids,'active':bool(ids)}
            db.execute('INSERT INTO products(category,name,data) VALUES(?,?,?)',(leaf,row['name'],json.dumps(payload,ensure_ascii=False)))
            created += 1
    return created,skipped


def link_entry(service, uid, product_id, campaign):
    import catalog
    catalog.require(service.s,'buy')
    if not on(service.s,'links'):
        raise Failure('لینک مستقیم محصولات خاموش است.')
    item = catalog.Catalog(service.s).product(product_id,True)
    service.membership(uid)
    check_sale(service.s,item['server_id'],'fixed')
    if on(service.s,'attribution'):
        with service.s.db() as db:
            db.execute('INSERT INTO rls_link_visits VALUES(?,?,?,?) ON CONFLICT(uid,product_id,campaign) DO UPDATE SET entered=excluded.entered',
                       (uid,item['id'],campaign,int(time.time())))
    catalog.product_view(service,uid,item['id'])


def record_source(db, store, uid, order_id, product_id):
    if not product_id or not on(store,'attribution'):
        return
    db.execute('''INSERT INTO rls_order_sources
      SELECT ?,product_id,campaign FROM rls_link_visits WHERE uid=? AND product_id=? AND entered>=?
      ORDER BY entered DESC,rowid DESC LIMIT 1''',(order_id,uid,product_id,int(time.time())-7*86400))


def receipt_duplicate(store, order):
    if not on(store,'duplicate_receipts') or not order['receipt']:
        return None
    rows = store.rows('''SELECT o.id FROM orders o WHERE o.id<>? AND o.receipt<>'' AND
      (o.receipt=? OR o.id IN (SELECT a.order_id FROM rls_receipt_images a JOIN rls_receipt_images b ON a.image_key=b.image_key WHERE b.order_id=? AND b.image_key<>''))
      ORDER BY o.id LIMIT 1''',(order['id'],order['receipt'],order['id']))
    return rows[0]['id'] if rows else None


def receipt_age(store, order):
    rows = store.rows('SELECT received FROM rls_receipt_images WHERE order_id=?',(order['id'],))
    return max(0,(int(time.time())-(rows[0]['received'] if rows else order['created']))//60)


def copy_product(store, product_id, title):
    from catalog import Catalog, DEFAULT_PRODUCT, name
    c = Catalog(store)
    item = c.product(product_id)
    data = {k:item[k] for k in DEFAULT_PRODUCT}
    data['active'] = False
    return c.save_product(item['category'],name(title),data,set(item['inbounds']),0)


def storefront_preview(store):
    from catalog import Catalog, menu, modes
    c = Catalog(store)
    cfg = settings(store)
    categories = {d['id']:d for d in c.categories(True)}
    products = [item for item in c.products(visible=True) if modes(item,False,store,cfg)]
    return cfg, menu(store), categories, products
