"""Local account setup and read-only search-notification intake UI."""
from dataclasses import asdict
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from .mailbox import MailboxConfig, MailboxCollector, MailboxError, HOSTS


class MailService:
    def __init__(self, inbox, vault, events, closing):
        self.inbox, self.vault, self.events, self.closing = inbox, vault, events, closing
        self.stop = threading.Event()
        self.thread = None
        self.autoru_service = None

    def start(self, config, *, save=True):
        if self.closing.is_set():
            raise ValueError('Приложение завершается')
        if self.thread is not None and self.thread.is_alive():
            raise ValueError('Сначала отключите прежнее получение почты и дождитесь завершения')
        if save:
            self.vault.save('mail', asdict(config))
        self.stop.clear()
        def receive():
            failures = 0
            while not self.stop.is_set() and not self.closing.is_set():
                try:
                    outcome = MailboxCollector(self.inbox, config).poll_once(self.stop)
                    failures = 0
                    self.events.put(('mail', f"Почта проверена: писем {outcome['received']}, "
                                     f"ссылки в {outcome['accepted']}; источник и цены ещё не подтверждены."))
                except MailboxError as error:
                    failures += 1
                    self.events.put(('mail', str(error)))
                    if error.code in ('auth', 'folder', 'storage') or failures >= 3:
                        break
                except Exception:
                    self.events.put(('mail', 'Почта остановлена: проверьте настройки и доступ.'))
                    break
                self.stop.wait(90)
        self.thread = threading.Thread(target=receive, name='perekup-mail', daemon=True)
        self.thread.start()

    def resume(self):
        stored = self.vault.load('mail')
        if stored is not None:
            self.start(MailboxConfig(**stored), save=False)

    def forget(self):
        self.stop.set()
        self.vault.delete('mail')

    def show(self, root):
        dialog = tk.Toplevel(root)
        dialog.title('Источники — уведомления сохранённых поисков')
        dialog.transient(root)
        dialog.geometry(f'{min(850,root.winfo_screenwidth()-80)}x{min(600,root.winfo_screenheight()-160)}')
        ttk.Button(dialog, text='Закрыть', command=dialog.destroy).pack(side='bottom', pady=6)
        content = ttk.Frame(dialog, padding=12); content.pack(fill='both', expand=True)
        ttk.Label(content, text='Письма Дрома и Авто.ру → очередь непроверенных ссылок').pack(anchor='w')
        ttk.Label(content, text='Только выделенная почтовая папка. Создайте правило доставки уведомлений в Perekup.\n'
                  'Цена и актуальность из одной ссылки неизвестны; сообщения продавцам не отправляются.',
                  wraplength=760).pack(anchor='w', pady=(3,8))
        form = ttk.Frame(content); form.pack(fill='x')
        host = tk.StringVar(value=HOSTS[0]); user = tk.StringVar(); password = tk.StringVar(); folder = tk.StringVar(value='Perekup')
        values = [('IMAP-сервер', host), ('Адрес почты', user), ('Пароль приложения почты', password), ('Выделенная папка (латиница)', folder)]
        for row, (label, variable) in enumerate(values):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky='w', pady=2)
            if row == 0:
                ttk.Combobox(form, textvariable=variable, values=HOSTS, state='readonly', width=36).grid(row=row,column=1,sticky='ew')
            else:
                ttk.Entry(form, textvariable=variable, show='*' if variable is password else '', width=38).grid(row=row,column=1,sticky='ew')
        form.columnconfigure(1, weight=1)
        local_status = tk.StringVar(value='Настройки сохраняются только шифрованием текущего пользователя Windows.')
        ttk.Label(content, textvariable=local_status, wraplength=760).pack(anchor='w', pady=5)
        actions = ttk.Frame(content); actions.pack(fill='x', pady=3)
        candidates = ttk.Treeview(content, columns=('source','id','state'), show='headings', height=4)
        for key,label,width in [('source','Источник',110),('id','ID объявления',170),('state','Проверка',280)]:
            candidates.heading(key, text=label); candidates.column(key,width=width)
        candidates.pack(fill='both', expand=True, pady=5)
        selected = tk.StringVar(value='Непроверенные ссылки не становятся карточками с выдуманной ценой.')
        ttk.Label(content, textvariable=selected, wraplength=760).pack(anchor='w')
        def refresh():
            for item in candidates.get_children(): candidates.delete(item)
            for item in self.inbox.candidates(limit=100):
                candidates.insert('', 'end', iid=str(item['id']), values=(item['provider'],item['external_id'],'Цена и источник не подтверждены'), tags=(item['url'],))
            with self.inbox.runtime.store.db() as c:
                counts = {row[0]:row[1] for row in c.execute('SELECT status,count(*) FROM notification_events GROUP BY status')}
            local_status.set(f"Писем принято: {counts.get('accepted',0)}; без прямых ссылок: {counts.get('no_references',0)}; отклонено: {counts.get('rejected_sender',0)}. " + ('Получение работает.' if self.thread is not None and self.thread.is_alive() else 'Почта не подключена.'))
        def select(event=None):
            ids=candidates.selection()
            if ids: selected.set(candidates.item(ids[0], 'tags')[0])
        def connect():
            try:
                config=MailboxConfig(host.get(),user.get().strip(),password.get(),folder.get().strip())
                self.start(config)
                password.set('')
                local_status.set('Доступ сохранён в DPAPI. Получение запущено; ждём фактический ответ сервера.')
            except Exception as error:
                messagebox.showerror('Подключение почты', str(error), parent=dialog)
        def forget():
            try:
                self.forget(); password.set(''); local_status.set('Доступ удалён. Текущий сетевой запрос завершится с тайм-аутом.')
            except Exception as error: messagebox.showerror('Почта',str(error),parent=dialog)
        for text, fn in [('Подключить почту',connect),('Отключить и забыть',forget),('Обновить список',refresh)]:
            ttk.Button(actions,text=text,command=fn).pack(side='left',padx=2)
        if self.autoru_service is not None:
            ttk.Button(actions,text='API Авто.ру',command=lambda:self.autoru_service.show(dialog)).pack(side='left',padx=2)
        candidates.bind('<<TreeviewSelect>>', select)
        refresh()
        def tick():
            if dialog.winfo_exists():
                refresh(); dialog.after(3000,tick)
        dialog.after(3000,tick)
        dialog.bind('<Escape>', lambda event: dialog.destroy())
        return dialog
