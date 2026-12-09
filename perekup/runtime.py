"""Transactional local director. Suggestions are drafts, never messages sent."""
import json, re
from .core import economics, money, now
from .finance import available
from .deals import seller_price_mentions
from .cards import build_deal_card, render_deal_card
from .intake import OPTIONAL, REQUIRED

SCHEMA='''
CREATE TABLE IF NOT EXISTS runtime_settings(id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL DEFAULT 0, budget INTEGER NOT NULL DEFAULT 2000000, pending_budget INTEGER);
INSERT OR IGNORE INTO runtime_settings(id) VALUES(1);
CREATE TABLE IF NOT EXISTS runtime_scheduler(id INTEGER PRIMARY KEY CHECK(id=1), foreground_streak INTEGER NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO runtime_scheduler(id) VALUES(1);
CREATE TABLE IF NOT EXISTS director_commands(event_key TEXT PRIMARY KEY, response TEXT NOT NULL, at TEXT NOT NULL);
'''

class Runtime:
    def __init__(self,store):
        self.store=store
        with store.db() as c: c.executescript(SCHEMA)
    def settings(self):
        with self.store.db() as c: return dict(c.execute('SELECT * FROM runtime_settings WHERE id=1').fetchone())
    def import_rows(self,rows,*,preserve_missing=False):
        if not isinstance(rows,list) or len(rows)>10000: raise ValueError('Ожидается список до 10 000 карточек')
        allowed=REQUIRED | set(OPTIONAL)
        if any(not isinstance(r,dict) or set(r)-allowed or not REQUIRED<=set(r) for r in rows): raise ValueError('Неверные поля импорта')
        with self.store.db() as c:
            ids=[]
            for row in rows:
                if preserve_missing:
                    old=c.execute('SELECT url,region,seller_type FROM listings WHERE source=? AND external_id=?',
                                  (row['source'],row['external_id'])).fetchone()
                    if old:
                        row={**dict(old),**row}
                ids.append(self.store._ingest(c,**row))
            return ids
    def _card(self,c,i):
        r=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone()
        if not r: return 'Карточка не найдена.'
        lines=[f"#{i} {r['title']} — {r['price']:,} ₽",r['url'] or '',f"Источник: {r['source']}; {'пауза' if r['paused'] else 'активно'}"]
        if r['resale'] is not None:
            e=economics(r['resale'],r['price'],r['costs'],r['target']); cap=min(e['ceiling'],max(0,available(c,c.execute('SELECT budget FROM runtime_settings').fetchone()[0],r['vehicle_id'])-r['costs'])); lines.append(f"Оценка владельца: {r['resale']:,} ₽; расходы/резерв: {r['costs']:,} ₽; потолок: {cap:,} ₽. Не подтверждено рынком.")
        else: lines.append('Оценка реализации не задана. Предложение цены запрещено.')
        lines.append('Последние сообщения (черновики не отправлены):')
        for m in reversed(c.execute('SELECT role,body,status FROM messages WHERE listing_id=? ORDER BY id DESC LIMIT 5',(i,)).fetchall()): lines.append(f"{m['role']} / {m['status']}: {m['body'][:250]}")
        return '\n'.join(lines)[:3500]
    def card(self,i):
        with self.store.db() as c: return self._card(c,i)
    def command(self,text,event_key=None):
        if not isinstance(text,str) or not text.strip() or len(text)>3000: raise ValueError('Некорректная команда директора')
        text=' '.join(text.lower().split())
        with self.store.db() as c:
            if event_key:
                existing=c.execute('SELECT response FROM director_commands WHERE event_key=?',(event_key,)).fetchone()
                if existing: return existing[0]
            s=c.execute('SELECT * FROM runtime_settings WHERE id=1').fetchone()
            if text in ('стоп','останови всех агентов','остановить всех'):
                c.execute('UPDATE runtime_settings SET paused=1,pending_budget=NULL WHERE id=1'); out='Локальная очередь остановлена. Внешняя отправка не подключена.'
            elif text in ('запуск','запусти всех','запустить локальную очередь'):
                c.execute('UPDATE runtime_settings SET paused=0 WHERE id=1'); out='Локальная очередь разрешена. Для работы нужен запущенный процесс программы.'
            elif text in ('статус','отчёт','отчет'):
                count=c.execute('SELECT count(*) FROM listings').fetchone()[0]; pending=c.execute("SELECT count(*) FROM tasks WHERE status='pending'").fetchone()[0]; drafts=c.execute("SELECT count(*) FROM messages WHERE status='draft'").fetchone()[0]
                out=f"Карточек: {count}; задач: {pending}; черновиков: {drafts}; бюджет: {s['budget']:,} ₽; очередь: {'остановлена' if s['paused'] else 'разрешена'}. Автоотправка продавцам не подключена."
            elif text in ('переговоры','покажи переговоры'):
                rs=c.execute("SELECT l.id,l.title,m.id AS mid,m.body FROM messages m JOIN listings l ON l.id=m.listing_id WHERE m.status='draft' AND l.paused=0 ORDER BY m.id DESC LIMIT 10").fetchall()
                out='\n'.join(f"#{r['id']} {r['title']} / черновик {r['mid']}: {r['body'][:180]}" for r in rs) or 'Актуальных черновиков нет.'
                out='Черновики, не отправленные продавцам:\n'+out
            elif text in ('очередь','покажи очередь'):
                rs=c.execute("SELECT t.kind,t.listing_id,l.title FROM tasks t JOIN listings l ON l.id=t.listing_id WHERE t.status='pending' AND l.paused=0 ORDER BY t.priority,t.id LIMIT 15").fetchall(); out='\n'.join(f"#{r['listing_id']} {r['title']} — {r['kind']}" for r in rs) or 'Очередь пуста.'
            elif text in ('подешевели','покажи автомобили, которые подешевели'):
                rs=c.execute('SELECT l.id,l.title,l.price,MAX(h.price) AS peak FROM listings l JOIN price_history h ON h.listing_id=l.id GROUP BY l.id HAVING l.price<MAX(h.price) ORDER BY peak-l.price DESC LIMIT 15').fetchall(); out='\n'.join(f"#{r['id']} {r['title']}: {r['peak']:,} → {r['price']:,} ₽" for r in rs) or 'Снижений в локальной базе нет.'
            elif re.fullmatch(r'(?:покажи )?(?:сделка|сделку) #?\d+',text):
                try: out=render_deal_card(build_deal_card(c,int(text.split()[-1].lstrip('#'))))
                except ValueError as exc: out=str(exc)
            elif re.fullmatch(r'карточка \d+',text): out=self._card(c,int(text.split()[1]))
            elif re.fullmatch(r'(?:покажи )?(?:переписка|переписку|история|историю) (?:карточки? )?#?\d+',text):
                i=int(text.split()[-1].lstrip('#'))
                listing=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone()
                if not listing: out='Карточка не найдена.'
                elif 'переписк' in text:
                    rows=c.execute('SELECT m.*,l.source FROM messages m JOIN listings l ON l.id=m.listing_id WHERE l.vehicle_id=? ORDER BY m.id DESC LIMIT 10',(listing['vehicle_id'],)).fetchall()
                    lines=[f'Переписка автомобиля #{i}. Последние 10 сообщений; черновики не отправлены.']
                    for row in reversed(rows):
                        lines.append(f"{row['at']} / #{row['listing_id']} / {row['role']} / {row['status']}: {row['body'][:260]}")
                    out='\n'.join(lines) if rows else 'Переписка автомобиля #'+str(i)+' пуста.'
                else:
                    rows=c.execute('SELECT h.*,l.source FROM price_history h JOIN listings l ON l.id=h.listing_id WHERE l.vehicle_id=? ORDER BY h.id DESC LIMIT 15',(listing['vehicle_id'],)).fetchall()
                    lines=[f'История цен объявления автомобиля #{i}; это не цены продажи.']
                    for row in reversed(rows):
                        lines.append(f"{row['at']} / #{row['listing_id']} / {row['source'][:80]}: {row['price']:,} ₽")
                    out='\n'.join(lines)
                out=out[:3500]
            elif re.fullmatch(r'перехвати (?:карточку )?#?\d+',text):
                i=int(text.split()[-1].lstrip('#'))
                listing=c.execute('SELECT vehicle_id FROM listings WHERE id=?',(i,)).fetchone()
                if not listing: out='Карточка не найдена.'
                else:
                    c.execute('UPDATE listings SET paused=1 WHERE vehicle_id=?',(listing['vehicle_id'],))
                    c.execute("UPDATE messages SET status='superseded' WHERE status='draft' AND listing_id IN (SELECT id FROM listings WHERE vehicle_id=?)",(listing['vehicle_id'],))
                    self.store._audit(c,'director_manual_takeover',i)
                    out=f'Автомобиль #{i} передан владельцу. Автоматическая обработка всех его карточек остановлена, черновики отменены. Сообщения продавцу не отправлены.'
            elif (proposal:=re.fullmatch(r'предложи ([\d ]+) по карточке #?(\d+)',text)):
                price=int(proposal.group(1).replace(' ','')); i=int(proposal.group(2)); money(price)
                if s['paused']: raise ValueError('Локальная очередь остановлена. Создание предложения запрещено')
                listing=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone()
                if not listing: raise ValueError('Карточка не найдена')
                # _draft checks the current valuation, available capital, contact
                # stop and cross-source VIN conversation inside this transaction.
                body=f"За {price:,} рублей готовы обсуждать продажу после проверки автомобиля?".replace(',',' ')
                mid=self.store._draft(c,i,body,price)
                # A new owner-directed price supersedes older unapproved drafts.
                c.execute("UPDATE messages SET status='superseded' WHERE listing_id=? AND status='draft' AND id<>?",(i,mid))
                out=f'Создан черновик #{mid} для карточки #{i}: {body}\nНе отправлено продавцу. Нужна проверка владельцем; покупка и осмотр не назначены.'
            elif re.fullmatch(r'(?:подтвердить )?бюджет [\d ]+',text):
                n=int(text.split('бюджет ')[1].replace(' ','')); money(n)
                if not n: raise ValueError('Бюджет должен быть положительным')
                if text.startswith('подтвердить'):
                    if s['pending_budget']!=n: out='Нет соответствующего запроса на изменение бюджета.'
                    else: c.execute('UPDATE runtime_settings SET budget=?,pending_budget=NULL WHERE id=1',(n,)); out=f'Бюджет изменён: {n:,} ₽. Старые черновики требуют повторной проверки.'
                else: c.execute('UPDATE runtime_settings SET pending_budget=? WHERE id=1',(n,)); out=f'Подтвердите командой: подтвердить бюджет {n}'
            else: out='Команды: статус, переговоры, очередь, подешевели, карточка ID, сделка ID, переписка ID, история ID, перехвати ID, предложи СУММА по карточке ID, стоп, запуск, бюджет СУММА, подтвердить бюджет СУММА. Суммы в целых рублях. Поддерживаются перечисленные команды и их простые варианты; произвольный язык не реализован.'
            if event_key: c.execute('INSERT INTO director_commands VALUES(?,?,?)',(event_key,out,now()))
            self.store._audit(c,'director_command',None); return out
    def run_once(self):
        # Pure local actions are committed in the same transaction as the task result.
        with self.store.db() as c:
            s=c.execute('SELECT * FROM runtime_settings').fetchone()
            if s['paused']: return None
            # Replies lead, but after five foreground tasks allow one oldest discovery task.
            # Persist the streak so restarts cannot starve the discovery queue.
            streak=c.execute('SELECT foreground_streak FROM runtime_scheduler WHERE id=1').fetchone()[0]
            t=None
            if streak>=5:
                t=c.execute("SELECT t.* FROM tasks t JOIN listings l ON l.id=t.listing_id WHERE t.status='pending' AND l.paused=0 AND t.kind='new' ORDER BY t.id LIMIT 1").fetchone()
            if t is None:
                t=c.execute("SELECT t.* FROM tasks t JOIN listings l ON l.id=t.listing_id WHERE t.status='pending' AND l.paused=0 ORDER BY t.priority,t.id LIMIT 1").fetchone()
            if not t: return None
            i=t['listing_id']; r=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone(); history=c.execute('SELECT * FROM messages WHERE listing_id=? ORDER BY id',(i,)).fetchall()
            result={'listing_id':i,'kind':t['kind'],'draft_id':None,'reason':''}
            # Older queued tasks must not overwrite an existing suggestion for the same conversation.
            latest_seller=max((m['id'] for m in history if m['role']=='seller'),default=0)
            if any(m['status']=='draft' and m['id']>latest_seller for m in history): result['reason']='Есть актуальный черновик'
            elif t['kind']=='review': result['reason']='Требуется ручная экспертиза'
            else:
                text=''; offer=None
                seller=next((m['body'].lower() for m in reversed(history) if m['role']=='seller'),'')
                mentions=seller_price_mentions(seller) if t['kind']=='reply' else []
                if mentions:
                    result['reason']='В ответе есть цена или условия. Требуется проверка владельцем; цена не согласована.'
                if not mentions and t['kind']=='reply' and r['resale'] is not None and re.search(r'торг\s+(?:есть|возможен)|готов\w*\s+торговаться',seller):
                    cap=min(max(0,available(c,s['budget'],r['vehicle_id'])-r['costs']),economics(r['resale'],r['price'],r['costs'],r['target'])['ceiling'],r['price'])
                    if cap>0: offer=cap*9//10 or cap; text=f'За {offer:,} рублей готовы обсуждать продажу после проверки автомобиля?'.replace(',',' ')
                if not text and not mentions:
                    if not history: text='Здравствуйте. Автомобиль ещё продаётся? Какое состояние по технике и кузову, есть ли торг?'
                    elif t['kind']=='price_drop': text='Подскажите, по какой цене сейчас готовы обсуждать продажу?'
                    elif t['kind']=='reply': text='Спасибо. Какую цену готовы обсуждать с учётом состояния автомобиля?'
                    else: result['reason']='Диалог уже существует'
                if text:
                    try: result['draft_id']=self.store._draft(c,i,text,offer); result['reason']='Черновик для проверки владельцем'
                    except ValueError as exc: result['reason']=str(exc)
            c.execute('UPDATE runtime_scheduler SET foreground_streak=? WHERE id=1',(0 if t['kind']=='new' else min(streak+1,5),))
            c.execute("UPDATE tasks SET status='done' WHERE id=?",(t['id'],)); self.store._audit(c,'local_task_complete',i); return result
