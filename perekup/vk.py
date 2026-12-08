"""Experimental VK community owner-only channel. No marketplace seller messages."""
import json, urllib.parse, urllib.request
from .llm import NoRedirect
from .core import now

def owner_message(update,group,owner):
    if type(group) is not int or group<=0 or type(owner) is not int or owner<=0: return None
    if not isinstance(update,dict) or type(update.get('group_id')) is not int or update.get('type')!='message_new' or update.get('group_id')!=group: return None
    obj=update.get('object'); m=obj.get('message') if isinstance(obj,dict) else None
    if not isinstance(m,dict) or type(m.get('from_id')) is not int or type(m.get('peer_id')) is not int or m.get('from_id')!=owner or m.get('peer_id')!=owner or m.get('out',0)!=0: return None
    mid=m.get('id'); text=m.get('text')
    if type(mid) is not int or mid<=0 or not isinstance(text,str) or not text.strip() or len(text)>3000: return None
    return f'vk:{group}:{owner}:{mid}',text

class VKBot:
    def __init__(self,runtime,group,owner,token,version='5.199'):
        if type(group) is not int or group<=0 or type(owner) is not int or owner<=0 or not token: raise ValueError('Нужны ID сообщества, владельца и токен')
        self.runtime=runtime; self.group=group; self.owner=owner; self.token=token; self.version=version
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        with runtime.store.db() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS vk_deliveries(
                event_key TEXT PRIMARY KEY, status TEXT NOT NULL,
                random_id INTEGER NOT NULL, answer TEXT NOT NULL,
                external_id INTEGER, updated TEXT NOT NULL)''')
            c.execute('CREATE UNIQUE INDEX IF NOT EXISTS vk_random_id_unique ON vk_deliveries(random_id)')
            c.execute('''CREATE TABLE IF NOT EXISTS vk_delivery_sequence(
                id INTEGER PRIMARY KEY CHECK(id=1), next_id INTEGER NOT NULL)''')
            c.execute('''INSERT OR IGNORE INTO vk_delivery_sequence
                SELECT 1,COALESCE(MAX(random_id),0)+1 FROM vk_deliveries''')
    def _json(self,request,timeout):
        try:
            with self.opener.open(request,timeout=timeout) as res:
                raw=res.read(2*1024*1024+1)
                if len(raw)>2*1024*1024: raise ValueError('oversized response')
                return json.loads(raw)
        except Exception: raise RuntimeError('Ошибка сети или формата ответа VK') from None
    def _api(self,method,**params):
        if method not in ('groups.getLongPollServer','messages.send'): raise ValueError('Метод не разрешён')
        data=urllib.parse.urlencode(dict(params,access_token=self.token,v=self.version)).encode()
        result=self._json(urllib.request.Request('https://api.vk.com/method/'+method,data=data),20)
        if not isinstance(result,dict) or 'response' not in result: raise RuntimeError('VK отклонил запрос; проверьте настройки сообщества и права токена')
        return result['response']
    def handle(self,update):
        item=owner_message(update,self.group,self.owner)
        if not item: return False
        key,text=item
        try: answer=self.runtime.command(text,key)
        except ValueError: answer='Команда не выполнена: неверные параметры. Проверьте сумму или запросите статус.'
        # Commit a claim BEFORE the external action. A crash or timeout leaves an
        # uncertain record; only a human may reconcile it. Never replay it blindly.
        with self.runtime.store.db() as c:
            if c.execute('SELECT 1 FROM vk_deliveries WHERE event_key=?',(key,)).fetchone(): return True
            rid=c.execute('SELECT next_id FROM vk_delivery_sequence WHERE id=1').fetchone()[0]
            if type(rid) is not int or not 1<=rid<=2147483647:
                raise RuntimeError('Исчерпаны идентификаторы доставки VK. Отправка остановлена; нужен ручной разбор.')
            c.execute("INSERT INTO vk_deliveries VALUES(?,?,?,?,?,?)",(key,'sending',rid,answer,None,now()))
            c.execute('UPDATE vk_delivery_sequence SET next_id=? WHERE id=1',(rid+1,))
        try:
            external_id=self._api('messages.send',peer_id=self.owner,random_id=rid,message=answer)
            if type(external_id) is not int or external_id<=0:
                raise RuntimeError('VK не подтвердил ID сообщения')
        except Exception:
            with self.runtime.store.db() as c:
                c.execute("UPDATE vk_deliveries SET status='uncertain',updated=? WHERE event_key=?",(now(),key))
            raise RuntimeError('Результат отправки VK неизвестен. Автоповтор запрещён; проверьте сообщения сообщества.') from None
        with self.runtime.store.db() as c:
            c.execute("UPDATE vk_deliveries SET status='sent',external_id=?,updated=? WHERE event_key=?",(external_id,now(),key))
        return True
    def deliveries(self):
        """Owner diagnostics. 'sending' after a crash also requires reconciliation."""
        with self.runtime.store.db() as c:
            return [dict(r) for r in c.execute('SELECT event_key,status,external_id,updated FROM vk_deliveries ORDER BY updated DESC')]
    @staticmethod
    def _valid_ts(value):
        return (type(value) is int and value>=0) or (isinstance(value,str) and bool(value) and value.isascii() and value.isdigit())
    @classmethod
    def _poll_info(cls,info):
        if (not isinstance(info,dict) or not isinstance(info.get('server'),str)
                or not isinstance(info.get('key'),str) or not info['key'] or not cls._valid_ts(info.get('ts'))):
            raise RuntimeError('Неверная структура настроек Long Poll VK')
        try:
            u=urllib.parse.urlsplit(info['server']); host=u.hostname or ''
            valid=(u.scheme=='https' and not u.username and not u.password and not u.fragment
                   and u.port in (None,443) and (host=='vk.com' or host.endswith('.vk.com') or host=='vk.ru' or host.endswith('.vk.ru')))
        except ValueError:
            valid=False
        if not valid: raise RuntimeError('Неожиданный адрес Long Poll VK')
        return u
    @classmethod
    def _poll_result(cls,result):
        if not isinstance(result,dict): raise RuntimeError('Неверная структура ответа Long Poll VK')
        if 'failed' in result:
            if type(result['failed']) is not int or result['failed'] not in (1,2,3):
                raise RuntimeError('Неизвестный статус Long Poll VK')
            if result['failed']==1 and not cls._valid_ts(result.get('ts')):
                raise RuntimeError('В ответе Long Poll VK отсутствует корректная метка ts')
        elif (not cls._valid_ts(result.get('ts')) or not isinstance(result.get('updates'),list)
              or any(not isinstance(item,dict) for item in result['updates'])):
            raise RuntimeError('Неверные события или метка ts Long Poll VK')
    def run(self,stop):
        while not stop.is_set():
            info=self._api('groups.getLongPollServer',group_id=self.group)
            u=self._poll_info(info); server=info['server']; ts=info['ts']; key=info['key']
            while not stop.is_set():
                params=urllib.parse.urlencode({'act':'a_check','key':key,'ts':ts,'wait':15})
                result=self._json(urllib.request.Request(server+('&' if u.query else '?')+params),25)
                self._poll_result(result)
                if 'failed' in result:
                    if result['failed']==1: ts=result['ts']; continue
                    break
                for update in result['updates']:
                    if stop.is_set(): return
                    self.handle(update)
                ts=result['ts']
