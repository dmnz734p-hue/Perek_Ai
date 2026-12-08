"""Experimental VK community owner-only channel. No marketplace seller messages."""
import json, hashlib, urllib.parse, urllib.request
from .llm import NoRedirect

def owner_message(update,group,owner):
    if not isinstance(update,dict) or update.get('type')!='message_new' or update.get('group_id')!=group: return None
    obj=update.get('object'); m=obj.get('message') if isinstance(obj,dict) else None
    if not isinstance(m,dict) or m.get('from_id')!=owner or m.get('peer_id')!=owner or m.get('out',0)!=0: return None
    mid=m.get('id'); text=m.get('text')
    if type(mid) is not int or mid<=0 or not isinstance(text,str) or not text.strip() or len(text)>3000: return None
    return f'vk:{group}:{owner}:{mid}',text

class VKBot:
    def __init__(self,runtime,group,owner,token,version='5.199'):
        if type(group) is not int or group<=0 or type(owner) is not int or owner<=0 or not token: raise ValueError('Нужны ID сообщества, владельца и токен')
        self.runtime=runtime; self.group=group; self.owner=owner; self.token=token; self.version=version
        self.opener=urllib.request.build_opener(NoRedirect())
    def _json(self,request,timeout):
        try:
            with self.opener.open(request,timeout=timeout) as res: return json.loads(res.read(2*1024*1024))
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
        key,text=item; answer=self.runtime.command(text,key)
        # Same incoming event always has same random_id; VK dedup semantics must be tested live.
        rid=int.from_bytes(hashlib.sha256(key.encode()).digest()[:4],'big')%2147483647 or 1
        self._api('messages.send',peer_id=self.owner,random_id=rid,message=answer); return True
    def run(self,stop):
        while not stop.is_set():
            info=self._api('groups.getLongPollServer',group_id=self.group); server=info['server']; u=urllib.parse.urlsplit(server); host=u.hostname or ''
            if u.scheme!='https' or u.username or u.password or u.fragment or u.port not in (None,443) or not (host=='vk.com' or host.endswith('.vk.com') or host=='vk.ru' or host.endswith('.vk.ru')): raise RuntimeError('Неожиданный адрес Long Poll')
            ts=info['ts']; key=info['key']
            while not stop.is_set():
                params=urllib.parse.urlencode({'act':'a_check','key':key,'ts':ts,'wait':15}); result=self._json(urllib.request.Request(server+('&' if u.query else '?')+params),25)
                if 'failed' in result:
                    if result['failed']==1 and 'ts' in result: ts=result['ts']; continue
                    break
                for update in result.get('updates',[]):
                    if stop.is_set(): return
                    self.handle(update)
                ts=result['ts']
