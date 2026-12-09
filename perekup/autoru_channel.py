"""Opt-in, inbound-only adapter for documented Auto.ru existing-room APIs.

No login/password collection, room creation, message send or browser access.
Platform-issued access and owner permission are prerequisites, not inferred here.
"""
from dataclasses import dataclass
import json
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError

from .core import now
from .llm import NoRedirect

BASE='https://apiauto.ru/1.0'
PATHS={'/chat/room/light','/chat/message/'}
MAX_RESPONSE=2*1024*1024
_ID=re.compile(r'[A-Za-z0-9_.:-]{1,200}')
_OFFER=re.compile(r'[0-9]{5,15}-[a-f0-9]{8}')
_SCHEMA='''CREATE TABLE IF NOT EXISTS autoru_room_bindings(
 account_key TEXT NOT NULL,room_id TEXT NOT NULL,listing_id INTEGER NOT NULL REFERENCES listings(id),
 offer_id TEXT NOT NULL,current_user_id TEXT NOT NULL,seller_user_id TEXT NOT NULL,confirmed_at TEXT NOT NULL,
 PRIMARY KEY(account_key,room_id));
CREATE TABLE IF NOT EXISTS autoru_received_evidence(
 account_key TEXT NOT NULL,room_id TEXT NOT NULL,message_id TEXT NOT NULL,listing_id INTEGER NOT NULL REFERENCES listings(id),
 author_id TEXT NOT NULL,source_created TEXT NOT NULL,received_at TEXT NOT NULL,raw_body TEXT,content_type TEXT,
 PRIMARY KEY(account_key,room_id,message_id));'''


def _identifier(value):
    if not isinstance(value,str) or not _ID.fullmatch(value): raise ValueError('Некорректный идентификатор API Авто.ру')
    return value


def _offer_url(value):
    try:
        url=urlsplit(value)
        parts=url.path.strip('/').split('/')
        if (url.scheme=='https' and url.netloc=='auto.ru' and len(parts)==6
                and parts[:3]==['cars','used','sale']
                and all(re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,80}', part) for part in parts[3:5])
                and _OFFER.fullmatch(parts[-1])):
            return parts[-1]
    except (ValueError,TypeError): pass
    raise ValueError('Нужна прямая HTTPS-ссылка объявления Авто.ру')


@dataclass(frozen=True)
class ExistingRoom:
    room_id: str
    offer_id: str | None
    current_user_id: str
    participant_ids: tuple[str,...]


@dataclass(frozen=True)
class RoomMessage:
    message_id: str
    room_id: str
    author_id: str
    created: str
    content_type: str
    body: str
    me: bool


@dataclass(frozen=True)
class ReceiveResult:
    listing_id: int
    imported: int
    duplicate: int
    ignored_own: int
    needs_review: tuple[str,...]
    next_cursor: str | None


class AutoruChannel:
    def __init__(self,store,api_token,session_id,*,read_enabled=False,account_key='owner'):
        if (not isinstance(api_token,str) or not api_token or len(api_token)>4096
                or not isinstance(session_id,str) or not session_id or len(session_id)>4096
                or any(ch in api_token+session_id for ch in '\r\n')):
            raise ValueError('API-реквизиты вводятся локально и должны быть непустыми')
        if not isinstance(account_key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',account_key):
            raise ValueError('Нужен постоянный локальный псевдоним аккаунта без секретов')
        if type(read_enabled) is not bool: raise ValueError('Нужно явное разрешение чтения')
        self.store=store; self._token=api_token; self._session=session_id
        self.read_enabled=read_enabled; self.account_key=account_key
        self._opener=build_opener(ProxyHandler({}),NoRedirect())
        with store.db() as c:
            c.executescript(_SCHEMA)
            columns={r['name'] for r in c.execute('PRAGMA table_info(autoru_received_evidence)')}
            for name in ('raw_body','content_type'):
                if name not in columns: c.execute('ALTER TABLE autoru_received_evidence ADD COLUMN '+name+' TEXT')

    def _get(self,path,params):
        if not self.read_enabled: raise ValueError('Чтение Авто.ру не разрешено владельцем; права API должны быть выданы площадкой')
        if path not in PATHS: raise ValueError('Метод API Авто.ру не разрешён')
        allowed={'only_unread'} if path=='/chat/room/light' else {'room_id','from','count','asc'}
        if set(params)-allowed: raise ValueError('Параметр API Авто.ру не разрешён')
        request=Request(BASE+path+'?'+urlencode(params),headers={
            'Accept':'application/json','x-authorization':self._token,'x-session-id':self._session},method='GET')
        try:
            with self._opener.open(request,timeout=20) as response:
                raw=response.read(MAX_RESPONSE+1)
            if len(raw)>MAX_RESPONSE: raise ValueError('oversized')
            result=json.loads(raw)
            if not isinstance(result,dict) or result.get('status')!='SUCCESS' or result.get('error'):
                raise ValueError('rejected')
            return result
        except HTTPError as exc:
            if exc.code in (401,403):
                self.read_enabled=False
                raise RuntimeError('Авто.ру не подтвердил права API/сессию; чтение остановлено') from None
            if exc.code==429:
                self.read_enabled=False
                raise RuntimeError('Авто.ру ограничил частоту; чтение остановлено, автоматического повтора нет') from None
            raise RuntimeError('Ошибка чтения API Авто.ру; проверьте соединение и права') from None
        except Exception:
            raise RuntimeError('Некорректный ответ или ошибка чтения API Авто.ру') from None

    def list_existing_rooms(self):
        rows=self._get('/chat/room/light',{'only_unread':'false'}).get('rooms')
        if not isinstance(rows,list) or len(rows)>1000: raise RuntimeError('Список комнат Авто.ру имеет неподдерживаемый размер/формат')
        result=[]; seen=set()
        try:
            for row in rows:
                room=_identifier(row['id']); me=_identifier(row['me'])
                users=tuple(_identifier(user['id']) for user in row['users'])
                if room in seen or len(users)>20 or len(set(users))!=len(users) or me not in users: raise ValueError()
                seen.add(room)
                offer=row.get('subject',{}).get('offer',{}).get('source',{})
                offer_id=offer.get('id') if offer.get('category')=='cars' else None
                if offer_id is not None and (not isinstance(offer_id,str) or not _OFFER.fullmatch(offer_id)): raise ValueError()
                result.append(ExistingRoom(room,offer_id,me,users))
        except (KeyError,ValueError,TypeError,AttributeError):
            raise RuntimeError('Не удалось проверить структуру комнат Авто.ру') from None
        return tuple(result)

    def read_room_messages(self,room_id,*,after_message_id=None,count=50):
        _identifier(room_id)
        if type(count) is not int or not 1<=count<=100: raise ValueError('Размер страницы должен быть 1–100')
        params={'room_id':room_id,'count':count,'asc':'true'}
        if after_message_id is not None: params['from']=_identifier(after_message_id)
        rows=self._get('/chat/message/',params).get('messages')
        if not isinstance(rows,list) or len(rows)>count: raise RuntimeError('Не удалось проверить размер страницы сообщений Авто.ру')
        result=[]; seen=set()
        try:
            for row in rows:
                mid=_identifier(row['id']); author=_identifier(row['author'])
                if row['room_id']!=room_id or mid in seen or type(row['me']) is not bool: raise ValueError()
                seen.add(mid); created=row['created']; payload=row['payload']
                if (not isinstance(created,str) or not created or len(created)>100
                        or not isinstance(payload['content_type'],str) or len(payload['content_type'])>80
                        or not isinstance(payload['value'],str) or not payload['value'].strip() or len(payload['value'])>10000): raise ValueError()
                result.append(RoomMessage(mid,room_id,author,created,payload['content_type'],payload['value'],row['me']))
        except (KeyError,ValueError,TypeError,AttributeError):
            raise RuntimeError('Не удалось проверить структуру сообщений Авто.ру') from None
        return tuple(result)

    def _room(self,room_id):
        matches=[room for room in self.list_existing_rooms() if room.room_id==room_id]
        if len(matches)!=1: raise ValueError('Нужна существующая комната текущей API-сессии')
        return matches[0]

    def bind_existing_room(self,room_id,listing_id,*,verified_offer_id,owner_confirmed=False):
        _identifier(room_id)
        if owner_confirmed is not True: raise ValueError('Владелец должен явно проверить соответствие комнаты, продавца и объявления')
        if type(listing_id) is not int or listing_id<=0: raise ValueError('Некорректный ID карточки')
        room=self._room(room_id)
        if room.offer_id!=verified_offer_id or len(room.participant_ids)!=2:
            raise ValueError('Нужна проверенная комната конкретного объявления с одним собеседником')
        seller=next(user for user in room.participant_ids if user!=room.current_user_id)
        with self.store.db() as c:
            listing=c.execute('SELECT source,url FROM listings WHERE id=?',(listing_id,)).fetchone()
            if not listing or listing['source']!='auto.ru' or _offer_url(listing['url'])!=verified_offer_id:
                raise ValueError('Комната не соответствует прямой ссылке локальной карточки Авто.ру')
            old=c.execute('SELECT * FROM autoru_room_bindings WHERE account_key=? AND room_id=?',(self.account_key,room_id)).fetchone()
            if old:
                if (old['listing_id'],old['offer_id'],old['current_user_id'],old['seller_user_id'])!=(listing_id,verified_offer_id,room.current_user_id,seller):
                    raise ValueError('Комната уже привязана иначе; автоматическая перепривязка запрещена')
                return
            if c.execute('SELECT 1 FROM autoru_room_bindings WHERE account_key=? AND listing_id=?',(self.account_key,listing_id)).fetchone():
                raise ValueError('Карточка уже имеет комнату; нужна ручная проверка')
            c.execute('INSERT INTO autoru_room_bindings VALUES(?,?,?,?,?,?,?)',(self.account_key,room_id,listing_id,verified_offer_id,room.current_user_id,seller,now()))
            self.store._audit(c,'autoru_room_verified_by_owner',listing_id)

    def receive_replies(self,room_id,*,after_message_id=None,count=50):
        _identifier(room_id)
        with self.store.db() as c:
            binding=c.execute('SELECT * FROM autoru_room_bindings WHERE account_key=? AND room_id=?',(self.account_key,room_id)).fetchone()
            if not binding: raise ValueError('Нет проверенной привязки комнаты к карточке')
            binding=dict(binding)
            listing=c.execute('SELECT source,url FROM listings WHERE id=?',(binding['listing_id'],)).fetchone()
            if not listing or listing['source']!='auto.ru' or _offer_url(listing['url'])!=binding['offer_id']:
                raise ValueError('Локальная карточка изменилась: нужно заново проверить привязку')
        room=self._room(room_id)
        if (room.offer_id!=binding['offer_id'] or room.current_user_id!=binding['current_user_id']
                or set(room.participant_ids)!={binding['current_user_id'],binding['seller_user_id']}):
            raise ValueError('Сессия или участники комнаты изменились; импорт остановлен')
        messages=self.read_room_messages(room_id,after_message_id=after_message_id,count=count)
        imported=duplicate=ignored=0; review=[]
        # Network reads are complete. Recheck the mapping and local URL under the
        # same write lock as all messages, refusal stops and provenance records.
        with self.store.db() as c:
            current=c.execute('SELECT * FROM autoru_room_bindings WHERE account_key=? AND room_id=?',(self.account_key,room_id)).fetchone()
            listing=c.execute('SELECT source,url FROM listings WHERE id=?',(binding['listing_id'],)).fetchone()
            if (not current or dict(current)!=binding or not listing or listing['source']!='auto.ru'
                    or _offer_url(listing['url'])!=binding['offer_id']):
                raise ValueError('Привязка или карточка изменилась во время чтения; импорт отменён')
            for message in messages:
                if message.me and message.author_id==binding['current_user_id']:
                    ignored+=1; continue
                if message.me or message.author_id!=binding['seller_user_id'] or message.content_type!='TEXT_PLAIN':
                    review.append(message.message_id); continue
                external=f'autoru:{self.account_key}:{room_id}:{message.message_id}'
                old=c.execute('SELECT * FROM autoru_received_evidence WHERE account_key=? AND room_id=? AND message_id=?',(self.account_key,room_id,message.message_id)).fetchone()
                if old and (old['author_id']!=message.author_id or old['source_created']!=message.created
                            or old['raw_body'] not in (None,message.body) or old['content_type'] not in (None,message.content_type)):
                    raise ValueError('Конфликт метаданных исходного сообщения; нужен ручной разбор')
                before=bool(c.execute("SELECT 1 FROM messages WHERE listing_id=? AND role='seller' AND external_id=?",(binding['listing_id'],external)).fetchone())
                self.store._record_message(c,binding['listing_id'],'seller',message.body,external)
                c.execute('INSERT INTO autoru_received_evidence(account_key,room_id,message_id,listing_id,author_id,source_created,received_at,raw_body,content_type) '
                          'VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(account_key,room_id,message_id) DO UPDATE SET raw_body=excluded.raw_body,content_type=excluded.content_type',
                          (self.account_key,room_id,message.message_id,binding['listing_id'],message.author_id,message.created,now(),message.body,message.content_type))
                if before: duplicate+=1
                else: imported+=1
        return ReceiveResult(binding['listing_id'],imported,duplicate,ignored,tuple(review),
                             messages[-1].message_id if messages and not review else None)
