"""Local acquisition desk; human-recorded evidence, no outbound marketplace actions."""
import re
from statistics import median
from .core import economics,money,now

SCHEMA='''
CREATE TABLE IF NOT EXISTS seller_offers(id INTEGER PRIMARY KEY,listing_id INTEGER NOT NULL REFERENCES listings(id),message_id INTEGER NOT NULL REFERENCES messages(id),price INTEGER NOT NULL,conditions TEXT NOT NULL,at TEXT NOT NULL,UNIQUE(message_id,price));
CREATE TABLE IF NOT EXISTS repair_quotes(category TEXT NOT NULL,source TEXT NOT NULL,price INTEGER NOT NULL,at TEXT NOT NULL,PRIMARY KEY(category,source));
'''

def estimate_market(rows):
    unique={}
    for key,price in rows:
        money(price)
        if not key or not price: raise ValueError('Нужен идентификатор аналога и положительная цена')
        if key in unique and unique[key]!=price: raise ValueError('Противоречивые цены одного аналога')
        unique[key]=price
    if len(unique)<5: raise ValueError('Не менее пяти независимых аналогов')
    m=int(median(unique.values()))
    return {'asking_median':m,'retail':m*97//100,'quick_sale':m*90//100,'exit':m*80//100,'count':len(unique),'method':'Сценарные коэффициенты, не подтверждённые цены сделок'}

class Desk:
    def __init__(self,runtime):
        self.runtime=runtime; self.store=runtime.store
        with self.store.db() as c: c.executescript(SCHEMA)
    def offer(self,i,msg,price,conditions):
        money(price)
        if not price or not isinstance(conditions,str) or len(conditions)>1000: raise ValueError('Некорректное предложение')
        with self.store.db() as c:
            m=c.execute("SELECT body FROM messages WHERE id=? AND listing_id=? AND role='seller' AND status='recorded'",(msg,i)).fetchone()
            if not m: raise ValueError('Нужно исходное сообщение продавца')
            numbers=[int(re.sub(r'\s','',s)) for s in re.findall(r'(?<!\d)\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)|(?<!\d)\d+(?!\d)',m[0]) if len(re.sub(r'\s','',s))<=12]
            if price not in numbers: raise ValueError('Сумма не найдена в исходном сообщении; уточните цену у продавца')
            c.execute('INSERT OR IGNORE INTO seller_offers(listing_id,message_id,price,conditions,at) VALUES(?,?,?,?,?)',(i,msg,price,conditions,now())); self.store._audit(c,'seller_offer_recorded_by_owner',i)
    def summary(self,i):
        with self.store.db() as c:
            r=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone()
            if not r: raise ValueError('Карточка не найдена')
            offer=c.execute('SELECT * FROM seller_offers WHERE listing_id=? ORDER BY message_id DESC,id DESC LIMIT 1',(i,)).fetchone()
            last=c.execute("SELECT MAX(id) FROM messages WHERE listing_id=? AND role='seller'",(i,)).fetchone()[0]
            budget=c.execute('SELECT budget FROM runtime_settings WHERE id=1').fetchone()[0]
            out={'seller_price':offer['price'] if offer else None,'profit':None,'ceiling':None,'state':'нет предложения','conditions':offer['conditions'] if offer else None,'source_message_id':offer['message_id'] if offer else None}
            if r['resale'] is not None:
                out['ceiling']=min(budget,economics(r['resale'],r['price'],r['costs'],r['target'])['ceiling'])
                if offer: out['profit']=economics(r['resale'],offer['price'],r['costs'],r['target'])['profit']
            if offer:
                if r['paused']: out['state']='контакт остановлен'
                elif last!=offer['message_id']: out['state']='предложение требует повторного подтверждения'
                elif out['ceiling'] is None: out['state']='нужна оценка'
                elif offer['price']<=out['ceiling']: out['state']='перспективное предложение'
                else: out['state']='выше закупочного потолка'
            return out
    def mark_sent(self,mid):
        """Owner attestation only, not network delivery proof."""
        with self.store.db() as c:
            m=c.execute('SELECT * FROM messages WHERE id=? AND role=\'assistant\'',(mid,)).fetchone()
            if not m: raise ValueError('Черновик не найден')
            if m['status']=='owner_confirmed_sent': return
            r=c.execute('SELECT * FROM listings WHERE id=?',(m['listing_id'],)).fetchone(); s=c.execute('SELECT * FROM runtime_settings').fetchone()
            if m['status']!='draft' or r['paused'] or s['paused'] or c.execute('SELECT 1 FROM contact_stops WHERE vehicle_id=?',(r['vehicle_id'],)).fetchone(): raise ValueError('Черновик неактуален или работа остановлена')
            if m['offer'] is not None and (r['resale'] is None or m['offer']>min(s['budget'],economics(r['resale'],r['price'],r['costs'],r['target'])['ceiling'])): raise ValueError('Цена выше действующего потолка')
            c.execute("UPDATE messages SET status='owner_confirmed_sent' WHERE id=?",(mid,)); self.store._audit(c,'owner_attested_sent',r['id'])
    def cost(self,category,source,price):
        money(price)
        if not category.strip() or not source.strip() or not price: raise ValueError('Укажите работу, источник и цену')
        with self.store.db() as c: c.execute('INSERT OR REPLACE INTO repair_quotes VALUES(?,?,?,?)',(category.strip(),source.strip(),price,now()))
    def cost_summary(self,category):
        with self.store.db() as c: vals=[r[0] for r in c.execute('SELECT price FROM repair_quotes WHERE category=?',(category,))]
        return {'count':len(vals),'median':int(median(vals)) if vals else None,'min':min(vals) if vals else None,'max':max(vals) if vals else None}
    def kpi(self):
        with self.store.db() as c:
            return {'listings':c.execute('SELECT count(*) FROM listings').fetchone()[0],'drafts':c.execute("SELECT count(*) FROM messages WHERE status='draft'").fetchone()[0],'sent':c.execute("SELECT count(*) FROM messages WHERE status='owner_confirmed_sent' OR role='owner'").fetchone()[0],'replies':c.execute("SELECT count(*) FROM messages WHERE role='seller'").fetchone()[0],'offers':c.execute('SELECT count(*) FROM seller_offers').fetchone()[0]}
