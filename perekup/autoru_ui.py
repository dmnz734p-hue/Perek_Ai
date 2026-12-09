"""Owner-operated read-only Auto.ru setup. No send, login or listing creation."""
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from .autoru_channel import AutoruChannel, _offer_url
from .core import now


class ReadOnlyAutoruService:
    def __init__(self,store,vault,events,closing):
        self.store,self.vault,self.events,self.closing=store,vault,events,closing
        self.thread=None; self.stop=threading.Event(); self._lock=threading.Lock()
        self.channel=None; self.rooms=(); self.preview=''; self.status='Авто.ру API не подключён.'; self._view=None
        with store.db() as c:
            c.execute('CREATE TABLE IF NOT EXISTS autoru_read_cursors(account_key TEXT NOT NULL,room_id TEXT NOT NULL,message_id TEXT NOT NULL,updated TEXT NOT NULL,PRIMARY KEY(account_key,room_id))')

    def _notify(self,text):
        self.status=text; self.events.put(('autoru',text))
        def draw():
            if not self.closing.is_set() and self._view: self._view()
        self.events.put(('callback',draw))

    def _task(self,work):
        if self.closing.is_set(): raise ValueError('Приложение завершается')
        if self.thread and self.thread.is_alive(): raise ValueError('Дождитесь завершения текущего чтения Авто.ру')
        self.stop.clear()
        def run():
            try: work()
            except Exception:
                with self._lock:
                    try:
                        saved=self.vault.load('autoru')
                        if saved and saved.get('enabled') is True:
                            saved['enabled']=False; self.vault.save('autoru',saved)
                    except Exception: pass
                self._notify('Авто.ру API: операция не выполнена. Проверьте права, сессию, привязку и сеть; отправки продавцам нет.')
        self.thread=threading.Thread(target=run,name='perekup-autoru-read',daemon=True); self.thread.start()

    def connect(self,api_token,session_id,*,save=True):
        if self.closing.is_set() or (self.thread and self.thread.is_alive()): raise ValueError('Дождитесь завершения текущего чтения')
        if save and not self.vault.available: raise ValueError('Сохранение реквизитов возможно только в DPAPI текущего пользователя Windows')
        def work():
            channel=AutoruChannel(self.store,api_token,session_id,read_enabled=True)
            rooms=channel.list_existing_rooms()
            with self._lock:
                if self.stop.is_set() or self.closing.is_set(): return
                if save: self.vault.save('autoru',{'api_token':api_token,'session_id':session_id,'enabled':True})
                self.channel=channel; self.rooms=rooms
            self._notify(f'Авто.ру API: чтение существующих комнат подтверждено сервером; комнат {len(rooms)}. Отправка отсутствует.')
        self.channel=None; self.rooms=(); self._notify('Проверяем фактический доступ к чтению Авто.ру…')
        self._task(work)

    def resume(self):
        saved=self.vault.load('autoru')
        if saved is not None:
            if type(saved) is not dict or set(saved)!={'api_token','session_id','enabled'}: raise ValueError('Подключите Авто.ру API заново')
            if saved['enabled'] is True: self.connect(saved['api_token'],saved['session_id'],save=False)

    def forget(self):
        with self._lock:
            self.stop.set(); self.vault.delete('autoru'); self.channel=None; self.rooms=()
        self._notify('Авто.ру отключён, защищённые реквизиты удалены. Текущий GET завершится с тайм-аутом.')

    def matching_listings(self,room):
        matches=[]
        for listing in self.store.all():
            if listing['source']!='auto.ru': continue
            try:
                if _offer_url(listing['url'])==room.offer_id: matches.append(listing)
            except ValueError: pass
        return matches

    def preview_room(self,room_id):
        channel=self.channel
        if not channel: raise ValueError('Сначала подтвердите доступ к API')
        def work():
            rows=channel.read_room_messages(room_id,count=50)
            if self.stop.is_set() or self.closing.is_set(): return
            self.preview='Только просмотр; запись в карточки не выполнена. Первые 50 сообщений, ниже последние 10:\n'+'\n'.join(f'{r.created} / {"владелец" if r.me else "собеседник"}: {r.body[:600]}' for r in rows[-10:])
            self._notify('Переписка прочитана для просмотра; привязка и цена не подтверждены.')
        self._task(work)

    def bind_and_receive(self,room,*,owner_confirmed=False):
        if owner_confirmed is not True: raise ValueError('Нужно явное подтверждение соответствия комнаты и продавца')
        channel=self.channel; matches=self.matching_listings(room)
        if not channel or len(matches)!=1: raise ValueError('Нужна ровно одна уже проверенная локальная карточка с точной ссылкой объявления')
        def work():
            channel.bind_existing_room(room.room_id,matches[0]['id'],verified_offer_id=room.offer_id,owner_confirmed=True)
            if self.stop.is_set() or self.closing.is_set(): return
            with self.store.db() as c:
                old=c.execute('SELECT message_id FROM autoru_read_cursors WHERE account_key=? AND room_id=?',(channel.account_key,room.room_id)).fetchone()
            result=channel.receive_replies(room.room_id,after_message_id=old['message_id'] if old else None,count=100)
            # Replies commit before the cursor. A crash here only causes safe replay.
            if result.next_cursor:
                with self.store.db() as c:
                    c.execute('INSERT INTO autoru_read_cursors VALUES(?,?,?,?) ON CONFLICT(account_key,room_id) DO UPDATE SET message_id=excluded.message_id,updated=excluded.updated',
                              (channel.account_key,room.room_id,result.next_cursor,now()))
            self._notify(f'Прочитана одна страница: новых ответов {result.imported}, повторов {result.duplicate}, ручная проверка {len(result.needs_review)}. Для следующей страницы нажмите снова. Сообщения продавцам не отправлялись.')
        self._task(work)

    def show(self,root):
        dialog=tk.Toplevel(root); dialog.title('Авто.ру API — только чтение существующих чатов'); dialog.transient(root)
        dialog.geometry(f'{min(850,root.winfo_screenwidth()-80)}x{min(600,root.winfo_screenheight()-120)}')
        box=ttk.Frame(dialog,padding=10); box.pack(fill='both',expand=True)
        ttk.Label(box,text='Нужны API-токен от менеджера и разрешённая API-сессия. Это не пароль аккаунта.\nЧаты не создаются; реквизиты сохраняются только в DPAPI Windows. Фонового опроса нет.',wraplength=790).pack(anchor='w')
        form=ttk.Frame(box); form.pack(fill='x',pady=6); token=tk.StringVar(); session=tk.StringVar(); consent=tk.BooleanVar()
        for row,(label,value) in enumerate((('API-токен',token),('ID API-сессии',session))):
            ttk.Label(form,text=label).grid(row=row,column=0,sticky='w'); ttk.Entry(form,textvariable=value,show='*').grid(row=row,column=1,sticky='ew',pady=2)
        form.columnconfigure(1,weight=1)
        ttk.Checkbutton(box,text='Площадка разрешила моему аккаунту чтение API; подключаю только чтение.',variable=consent).pack(anchor='w')
        state=tk.StringVar(value=self.status); ttk.Label(box,textvariable=state,wraplength=790).pack(anchor='w',pady=4)
        actions=ttk.Frame(box); actions.pack(fill='x')
        tree=ttk.Treeview(box,columns=('room','offer','card'),show='headings',height=4)
        for key,label,width in (('room','Существующая комната',250),('offer','Объявление',200),('card','Локальная карточка',240)):
            tree.heading(key,text=label); tree.column(key,width=width)
        tree.pack(fill='x',pady=5)
        preview=tk.Text(box,height=6,wrap='word',state='disabled'); preview.pack(fill='both',expand=True)
        def draw():
            if not dialog.winfo_exists(): return
            state.set(self.status); selected=tree.selection()
            for item in tree.get_children(): tree.delete(item)
            for index,room in enumerate(self.rooms):
                matches=self.matching_listings(room); label=f"#{matches[0]['id']} {matches[0]['title'][:45]}" if len(matches)==1 else 'Нет однозначной карточки; только просмотр'
                tree.insert('','end',iid=str(index),values=(room.room_id,room.offer_id or 'Не автомобиль',label))
            if selected and tree.exists(selected[0]): tree.selection_set(selected[0])
            preview.configure(state='normal'); preview.delete('1.0','end'); preview.insert('1.0',self.preview); preview.configure(state='disabled')
        self._view=draw
        def selected_room():
            ids=tree.selection()
            if not ids: raise ValueError('Выберите существующую комнату')
            return self.rooms[int(ids[0])]
        def guarded(action):
            def run():
                try: action()
                except Exception: messagebox.showerror('Авто.ру API','Операция недоступна: проверьте настройки, разрешения, выбор комнаты и локальную карточку.',parent=dialog)
            return run
        def connect():
            if not consent.get(): raise ValueError('Подтвердите разрешение чтения')
            self.connect(token.get(),session.get()); token.set(''); session.set('')
        def bind():
            room=selected_room(); matches=self.matching_listings(room)
            if len(matches)!=1: raise ValueError('Нет однозначной проверенной карточки')
            if messagebox.askyesno('Проверка владельца',f"Сверьте продавца и объявление: комната {room.room_id}\nКарточка #{matches[0]['id']}: {matches[0]['title']}\n{matches[0]['url']}\nПодтвердить привязку и только получить ответы?",parent=dialog): self.bind_and_receive(room,owner_confirmed=True)
        for label,action in (('Проверить и подключить',connect),('Просмотр сообщений',lambda:self.preview_room(selected_room().room_id)),('Сверить и получить страницу',bind),('Отключить и забыть',self.forget)):
            ttk.Button(actions,text=label,command=guarded(action)).pack(side='left',padx=2)
        ttk.Button(box,text='Закрыть',command=dialog.destroy).pack(pady=5); dialog.bind('<Escape>',lambda event:dialog.destroy()); draw()
        return dialog
