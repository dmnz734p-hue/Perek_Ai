"""Local acquisition desk; human-recorded evidence, no outbound marketplace actions."""
import re
from decimal import Decimal
from statistics import median
from .core import economics,money,now
from .finance import available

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

# Deliberately conservative extraction. Owner confirmation remains required;
# matching a number is evidence of a mention, never acceptance or a purchase.
_PRICE = re.compile(r"(?<![\w])(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+(?:[.,]\d{1,3})?)(?:\s*(?:тыс\.?|[кk](?!\w)|млн\.?))?(?!\w|[.,]\d)", re.I)

def seller_price_mentions(body):
    """Return price mentions and their original context; no LLM or side effects.

    Short bare amounts (e.g. '740') are understood as thousands only in a
    standalone reply or next to explicit bargaining language. Mileage, years,
    part costs, quoted history and complex negations require manual clarification.
    """
    if not isinstance(body,str): raise ValueError('Нужно исходное сообщение')
    text=body.lower().replace('ё','е')
    matches=list(_PRICE.finditer(text)); result=[]
    for match in matches:
        raw=match.group(); compact=re.sub(r'\s','',raw).replace(',','.')
        multiplier=1000000 if 'млн' in compact else 1000 if re.search(r'тыс|[кk]',compact) else 1
        number=re.sub(r'тыс\.?|млн\.?|[кk]','',compact)
        value=Decimal(number)*multiplier
        if value!=int(value): continue
        value=int(value)
        tail=text[match.end():match.end()+30]
        if re.match(r'\s*(?:км|километр|год|г\.|пробег)',tail): continue
        # Currency-sized bare integers are accepted as mentions; small numbers
        # need a price cue and must not be years / repair measurements.
        if multiplier==1 and value<10000:
            if 1900<=value<=2100: continue
            if not (len(matches)==1 and (text.strip()==raw.strip() or re.search(r'отдам|цена|за |окончательн|торг|предлага|готов|осмотр|кредит|\bпри\b|\bтолько\b|\bне\b',text))): continue
            value*=1000
        if not 0<value<=10**12: continue
        # Keep the whole original message as evidence so conditional wording
        # cannot disappear when the owner leaves the conditions field empty.
        kind='cash'
        if re.search(r'не\s+(?:пишите|беспокойте|звоните)|прекратите\s+(?:писать|общение)',text): kind='rejected'
        elif re.search(r'не\s+(?:отдам|продам|согласен|устраивает)|не\s+готов|мало|не\s+меньше|ниже|не\s+за|не\s+\d|не интерес',text): kind='rejected'
        elif '?' in text or re.search(r'\bне\b|\bнет\b|[«»]',text) or re.search(r'вы\s+(?:предлагали|предлагаете)|ваш[аиу]?\s+(?:цен|предлож)|раньше|было|ремонт|пробег|покраск|(?:сами|вы)\s+сказали',text): kind='uncertain'
        elif re.search(r'кредит|рассрочк|трейд|trade|обмен',text): kind='credit'
        elif re.search(r'\bесли\b|\bпри\b|\bпосле\b|\bтолько\b|\bбез\b|\bдо\b|сегодня|завтра',text): kind='conditional'
        result.append({'price':value,'kind':kind,'original':body,'mention':body[match.start():match.end()]})
    return result

def parse_seller_price(body,price):
    money(price)
    matches=[m for m in seller_price_mentions(body) if m['price']==price]
    if not matches: raise ValueError('Сумма не найдена как цена в исходном сообщении; уточните цену у продавца')
    if any(m['kind'] in ('rejected','uncertain') for m in matches):
        raise ValueError('Отказ, вопрос или неоднозначная цена: нужно новое уточнение продавца')
    # Multi-price replies require disambiguation rather than choosing a cheaper
    # credit/old price. Preserve the message and ask for an explicit cash quote.
    if len({m['price'] for m in seller_price_mentions(body)})>1:
        raise ValueError('Несколько цен в сообщении: уточните отдельную цену и условия')
    return matches[0]

class Desk:
    def __init__(self,runtime):
        self.runtime=runtime; self.store=runtime.store
        with self.store.db() as c:
            c.executescript(SCHEMA)
            if 'kind' not in {r['name'] for r in c.execute('PRAGMA table_info(seller_offers)')}:
                c.execute("ALTER TABLE seller_offers ADD COLUMN kind TEXT NOT NULL DEFAULT 'legacy_unverified'")
    def offer(self,i,msg,price,conditions):
        money(price)
        if not price or not isinstance(conditions,str) or len(conditions)>1000: raise ValueError('Некорректное предложение')
        with self.store.db() as c:
            m=c.execute("SELECT body FROM messages WHERE id=? AND listing_id=? AND role='seller' AND status='recorded'",(msg,i)).fetchone()
            if not m: raise ValueError('Нужно исходное сообщение продавца')
            evidence=parse_seller_price(m[0],price)
            if evidence['kind']!='cash':
                conditions=(m[0]+'; '+conditions).strip('; ')
            c.execute("INSERT INTO seller_offers(listing_id,message_id,price,conditions,at,kind) VALUES(?,?,?,?,?,?) ON CONFLICT(message_id,price) DO UPDATE SET conditions=excluded.conditions,at=excluded.at,kind=excluded.kind WHERE seller_offers.kind='legacy_unverified'",(i,msg,price,conditions,now(),evidence['kind'])); self.store._audit(c,'seller_offer_recorded_by_owner',i)

    def summary(self,i):
        with self.store.db() as c:
            r=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone()
            if not r: raise ValueError('Карточка не найдена')
            offer=c.execute('SELECT * FROM seller_offers WHERE listing_id=? ORDER BY message_id DESC,id DESC LIMIT 1',(i,)).fetchone()
            last=c.execute("SELECT MAX(id) FROM messages WHERE listing_id=? AND role='seller'",(i,)).fetchone()[0]
            budget=c.execute('SELECT budget FROM runtime_settings WHERE id=1').fetchone()[0]
            out={'seller_price':offer['price'] if offer else None,'offer_kind':offer['kind'] if offer else None,'original_message':None,'profit':None,'ceiling':None,'state':'нет предложения','conditions':offer['conditions'] if offer else None,'source_message_id':offer['message_id'] if offer else None}
            if r['resale'] is not None:
                out['ceiling']=min(max(0,available(c,budget,r['vehicle_id'])-r['costs']),economics(r['resale'],r['price'],r['costs'],r['target'])['ceiling'])
                if offer and offer['kind'] in ('cash','conditional'): out['profit']=economics(r['resale'],offer['price'],r['costs'],r['target'])['profit']
            if offer:
                out['original_message']=c.execute('SELECT body FROM messages WHERE id=?',(offer['message_id'],)).fetchone()[0]
                if r['paused']: out['state']='контакт остановлен'
                elif last!=offer['message_id']: out['state']='предложение требует повторного подтверждения'
                elif offer['kind']=='legacy_unverified': out['state']='старая запись: нужна повторная проверка источника'
                elif offer['kind']=='credit': out['state']='кредитная/обменная цена: нужна цена наличными'
                elif out['ceiling'] is None: out['state']='нужна оценка'
                elif offer['kind']=='conditional': out['state']='условная цена: требуется подтверждение условий'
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
            if m['status']!='draft' or r['paused'] or s['paused'] or c.execute('SELECT 1 FROM contact_stops WHERE vehicle_id=?',(r['vehicle_id'],)).fetchone() or c.execute('SELECT 1 FROM listings WHERE vehicle_id=? AND paused=1',(r['vehicle_id'],)).fetchone(): raise ValueError('Черновик неактуален или работа остановлена')
            if m['offer'] is not None and (r['resale'] is None or m['offer']>min(max(0,available(c,s['budget'],r['vehicle_id'])-r['costs']),economics(r['resale'],r['price'],r['costs'],r['target'])['ceiling'])): raise ValueError('Цена выше действующего потолка или свободного капитала')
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
            return {'listings':c.execute('SELECT count(*) FROM listings').fetchone()[0],'drafts':c.execute("SELECT count(*) FROM messages WHERE status='draft'").fetchone()[0],'sent':c.execute("SELECT count(*) FROM messages WHERE status='owner_confirmed_sent' OR role='owner'").fetchone()[0],'replies':c.execute("SELECT count(*) FROM messages WHERE role='seller'").fetchone()[0],'offers':c.execute("SELECT count(*) FROM seller_offers WHERE kind IN ('cash','conditional')").fetchone()[0],'credit_offers':c.execute("SELECT count(*) FROM seller_offers WHERE kind='credit'").fetchone()[0],'unverified_offers':c.execute("SELECT count(*) FROM seller_offers WHERE kind='legacy_unverified'").fetchone()[0]}
