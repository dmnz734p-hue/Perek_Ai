"""Local acquisition core. No external marketplace calls."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import uuid, re

PRIORITY={'reply':0,'negotiation':10,'price_drop':20,'new':30,'review':40}
def now(): return datetime.now(timezone.utc).isoformat()
def money(n):
    if type(n) is not int or not 0 <= n <= 10**12: raise ValueError('Некорректная сумма')
    return n
def economics(resale,buy,costs,target):
    for n in (resale,buy,costs,target): money(n)
    return {'profit':resale-buy-costs,'ceiling':max(0,resale-costs-target),'break_even':buy+costs}
SCHEMA='''
CREATE TABLE IF NOT EXISTS vehicles(id INTEGER PRIMARY KEY,vin TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS contact_stops(vehicle_id INTEGER PRIMARY KEY REFERENCES vehicles(id),at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS listings(id INTEGER PRIMARY KEY,vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),source TEXT NOT NULL,external_id TEXT NOT NULL,title TEXT NOT NULL,price INTEGER NOT NULL,url TEXT,region TEXT,seller_type TEXT,created TEXT,updated TEXT,paused INTEGER DEFAULT 0,resale INTEGER,costs INTEGER,target INTEGER,UNIQUE(source,external_id));
CREATE TABLE IF NOT EXISTS price_history(id INTEGER PRIMARY KEY,listing_id INTEGER REFERENCES listings(id),price INTEGER NOT NULL,at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,listing_id INTEGER REFERENCES listings(id),role TEXT NOT NULL,body TEXT NOT NULL,status TEXT NOT NULL,offer INTEGER,external_id TEXT NOT NULL,at TEXT NOT NULL,UNIQUE(listing_id,role,external_id));
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY,listing_id INTEGER REFERENCES listings(id),kind TEXT NOT NULL,priority INTEGER NOT NULL,event_key TEXT UNIQUE,status TEXT DEFAULT 'pending',at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,action TEXT NOT NULL,listing_id INTEGER,at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS tasks_priority ON tasks(status,priority,id);
CREATE INDEX IF NOT EXISTS prices_listing ON price_history(listing_id,id);
'''
class Store:
    def __init__(self,path):
        self.path=Path(path); self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as c: c.executescript(SCHEMA)
    @contextmanager
    def db(self):
        c=sqlite3.connect(self.path,timeout=10); c.row_factory=sqlite3.Row
        try:
            c.execute('PRAGMA foreign_keys=ON'); c.execute('PRAGMA journal_mode=WAL')
            c.execute('BEGIN IMMEDIATE'); yield c; c.commit()
        except BaseException: c.rollback(); raise
        finally: c.close()
    def _audit(self,c,action,i): c.execute('INSERT INTO audit(action,listing_id,at) VALUES(?,?,?)',(action,i,now()))
    def _task(self,c,i,kind,key):
        if kind not in PRIORITY: raise ValueError('Неизвестная задача')
        c.execute('INSERT OR IGNORE INTO tasks(listing_id,kind,priority,event_key,at) VALUES(?,?,?,?,?)',(i,kind,PRIORITY[kind],key,now()))
    def ingest(self,source,external_id,title,price,url='',region='',seller_type='неизвестно',vin=''):
        money(price)
        if price==0 or not all(isinstance(s,str) and s.strip() for s in (source,external_id,title)): raise ValueError('Укажите источник, ID, название и цену')
        vin=vin.strip().upper() or None
        if vin and not re.fullmatch('[A-HJ-NPR-Z0-9]{17}',vin): raise ValueError('VIN должен содержать 17 допустимых символов')
        with self.db() as c:
            old=c.execute('SELECT * FROM listings WHERE source=? AND external_id=?',(source,external_id)).fetchone()
            if old:
                i=old['id']; current=c.execute('SELECT vin FROM vehicles WHERE id=?',(old['vehicle_id'],)).fetchone()[0]
                if vin and current and current!=vin: raise ValueError('VIN изменился: нужна ручная проверка')
                if vin and not current:
                    same=c.execute('SELECT id FROM vehicles WHERE vin=?',(vin,)).fetchone()
                    if same:
                        c.execute('INSERT OR IGNORE INTO contact_stops SELECT ?,at FROM contact_stops WHERE vehicle_id=?',(same[0],old['vehicle_id']))
                        c.execute('UPDATE listings SET vehicle_id=? WHERE id=?',(same[0],i))
                        c.execute('UPDATE listings SET paused=1 WHERE vehicle_id=? AND EXISTS(SELECT 1 FROM contact_stops WHERE vehicle_id=?)',(same[0],same[0]))
                    else: c.execute('UPDATE vehicles SET vin=? WHERE id=?',(vin,old['vehicle_id']))
                c.execute('UPDATE listings SET title=?,price=?,url=?,region=?,seller_type=?,updated=? WHERE id=?',(title,price,url,region,seller_type,now(),i))
                if price!=old['price']:
                    p=c.execute('INSERT INTO price_history(listing_id,price,at) VALUES(?,?,?)',(i,price,now())).lastrowid
                    if price<old['price']: self._task(c,i,'price_drop',f'price:{p}')
                    self._audit(c,'price_changed',i)
                return i
            same=c.execute('SELECT id FROM vehicles WHERE vin=?',(vin,)).fetchone() if vin else None
            v=same[0] if same else c.execute('INSERT INTO vehicles(vin) VALUES(?)',(vin,)).lastrowid
            i=c.execute('INSERT INTO listings(vehicle_id,source,external_id,title,price,url,region,seller_type,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)',(v,source,external_id,title,price,url,region,seller_type,now(),now())).lastrowid
            c.execute('UPDATE listings SET paused=1 WHERE id=? AND EXISTS(SELECT 1 FROM contact_stops WHERE vehicle_id=?)',(i,v)); c.execute('INSERT INTO price_history(listing_id,price,at) VALUES(?,?,?)',(i,price,now())); self._task(c,i,'new',f'new:{i}'); self._audit(c,'ingest',i); return i
    def get(self,i):
        with self.db() as c:
            r=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone()
            if not r: raise ValueError('Автомобиль не найден')
            return dict(r)
    def all(self):
        with self.db() as c: return [dict(r) for r in c.execute('SELECT * FROM listings ORDER BY updated DESC')]
    def history(self,i):
        with self.db() as c: return [dict(r) for r in c.execute('SELECT * FROM price_history WHERE listing_id=? ORDER BY id',(i,))]
    def messages(self,i):
        with self.db() as c: return [dict(r) for r in c.execute('SELECT * FROM messages WHERE listing_id=? ORDER BY id',(i,))]
    def enqueue(self,i,kind,key):
        with self.db() as c: self._task(c,i,kind,key)
    def next_task(self):
        with self.db() as c:
            r=c.execute('SELECT t.* FROM tasks t JOIN listings l ON l.id=t.listing_id WHERE t.status=\'pending\' AND l.paused=0 ORDER BY t.priority,t.id LIMIT 1').fetchone(); return dict(r) if r else None
    def finish_task(self,i):
        with self.db() as c: c.execute("UPDATE tasks SET status='done' WHERE id=? AND status='pending'",(i,))
    def set_paused(self,i,paused):
        with self.db() as c:
            row=c.execute('SELECT vehicle_id FROM listings WHERE id=?',(i,)).fetchone()
            if not row: raise ValueError('Автомобиль не найден')
            if not paused and c.execute('SELECT 1 FROM contact_stops WHERE vehicle_id=?',(row[0],)).fetchone(): raise ValueError('Продавец отказался от контакта')
            c.execute('UPDATE listings SET paused=? WHERE vehicle_id=?',(int(paused),row[0]));
            if paused: c.execute("UPDATE messages SET status='superseded' WHERE status='draft' AND listing_id IN (SELECT id FROM listings WHERE vehicle_id=?)",(row[0],))
            self._audit(c,'pause' if paused else 'resume',i)
    def set_economics(self,i,resale,costs,target):
        for n in (resale,costs,target): money(n)
        if not resale: raise ValueError('Укажите оценку реализации')
        with self.db() as c: c.execute('UPDATE listings SET resale=?,costs=?,target=? WHERE id=?',(resale,costs,target,i)); self._audit(c,'economics',i)
    def record_message(self,i,role,body,external_id=None):
        if role not in ('seller','owner') or not isinstance(body,str) or not body.strip(): raise ValueError('Некорректное сообщение')
        with self.db() as c:
            cur=c.execute('INSERT OR IGNORE INTO messages(listing_id,role,body,status,external_id,at) VALUES(?,?,?,?,?,?)',(i,role,body.strip(),'recorded',external_id or uuid.uuid4().hex,now()))
            if cur.rowcount and role=='seller':
                c.execute("UPDATE messages SET status='superseded' WHERE listing_id=? AND status='draft'",(i,))
                self._task(c,i,'reply',f'msg:{cur.lastrowid}')
                if re.search(r'не\s+(?:пишите|беспокойте|звоните)|прекратите\s+(?:писать|общение)',body,re.I):
                    c.execute('INSERT OR IGNORE INTO contact_stops SELECT vehicle_id,? FROM listings WHERE id=?',(now(),i)); c.execute('UPDATE listings SET paused=1 WHERE vehicle_id=(SELECT vehicle_id FROM listings WHERE id=?)',(i,)); self._audit(c,'contact_stop',i)
    def draft(self,i,body,offer=None):
        with self.db() as c: return self._draft(c,i,body,offer)
    def _draft(self,c,i,body,offer=None):
        if not isinstance(body,str) or not body.strip() or len(body)>3000: raise ValueError('Некорректный черновик')
        r=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone()
        if not r or r['paused'] or c.execute('SELECT 1 FROM contact_stops WHERE vehicle_id=?',(r['vehicle_id'],)).fetchone(): raise ValueError('Переговоры остановлены')
        if offer is not None:
            money(offer)
            if offer==0 or r['resale'] is None or offer>economics(r['resale'],r['price'],r['costs'],r['target'])['ceiling']: raise ValueError('Предложение превышает потолок или оценка не задана')
        other=c.execute("SELECT 1 FROM messages m JOIN listings l ON l.id=m.listing_id WHERE l.vehicle_id=? AND l.id<>? AND m.role IN ('owner','assistant') LIMIT 1",(r['vehicle_id'],i)).fetchone()
        if other: raise ValueError('По этому VIN уже есть диалог на другой карточке')
        dup=c.execute("SELECT 1 FROM messages WHERE listing_id=? AND body=? AND role IN ('assistant','owner')",(i,body.strip())).fetchone()
        if dup: raise ValueError('Такое сообщение уже записано')
        mid=c.execute('INSERT INTO messages(listing_id,role,body,status,offer,external_id,at) VALUES(?,?,?,?,?,?,?)',(i,'assistant',body.strip(),'draft',offer,uuid.uuid4().hex,now())).lastrowid
        self._audit(c,'draft_created',i); return mid
    def backup(self,destination):
        dest=Path(destination)
        if dest.resolve()==self.path.resolve(): raise ValueError('Нельзя перезаписать рабочую базу')
        with self.db() as c: pass
        src=sqlite3.connect(self.path); dst=sqlite3.connect(dest)
        try: src.backup(dst)
        finally: src.close(); dst.close()
