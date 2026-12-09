import os, sys, threading, queue, time, tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from tkinter import font as tkfont
from pathlib import Path
from perekup.core import Store,economics
from perekup.llm import draft_local
from perekup.runtime import Runtime
from perekup.vk import VKBot
from perekup.deals import Desk, estimate_market
from perekup.finance import CapitalBook
from perekup.cards import build_deal_card, render_deal_card
from perekup.soak import Monitor
from perekup.model_bundle import BundledRuntime
from perekup.intake import read_import
from perekup.credentials import SecretVault
from perekup.inbox import Inbox
from perekup.mailbox import DEFAULT_SENDERS
from perekup.sources_ui import MailService
from perekup.model_install import ModelInstaller, VerifiedModelRuntime, InstallCancelled
from perekup.autoru_ui import ReadOnlyAutoruService

def main(*,data_dir=None,recovered=False):
    data_dir=Path(data_dir) if data_dir is not None else Path(os.getenv('LOCALAPPDATA') or Path.home()/'.local/share')/'PerekupAI'
    db=Store(data_dir/'data.sqlite')
    runtime=Runtime(db); desk=Desk(runtime); capital=CapitalBook(runtime); events=queue.Queue(); closing=threading.Event(); worker_stop=threading.Event(); vk_stop=threading.Event(); vk_thread=None; worker_thread=None; ai_thread=None; clean_exit=False
    monitor=Monitor(db)
    vault=SecretVault(data_dir/'secrets')
    inbox=Inbox(runtime,DEFAULT_SENDERS)
    mail_service=MailService(inbox,vault,events,closing)
    autoru_service=ReadOnlyAutoruService(db,vault,events,closing)
    mail_service.autoru_service=autoru_service
    install_stop=threading.Event(); install_thread=None
    bundle_dir=(Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parents[1])/'model-bundle'
    owned_model=None
    root=tk.Tk(); root.title('PEREKUP AI PRO | Локальное ядро 0.3')
    width=min(1050,root.winfo_screenwidth()-64); height=min(720,root.winfo_screenheight()-128)
    root.geometry(f'{width}x{height}+16+16'); root.minsize(min(950,width),min(650,height))
    family='Segoe UI' if os.name=='nt' else 'DejaVu Sans'
    for name in ('TkDefaultFont','TkTextFont','TkMenuFont','TkHeadingFont','TkCaptionFont'):
        tkfont.nametofont(name,root=root).configure(family=family,size=10)
    style=ttk.Style(root); style.configure('Treeview',rowheight=29); style.configure('Title.TLabel',font=(family,20,'bold'))
    frame=ttk.Frame(root,padding=18); frame.pack(fill='both',expand=True)
    ttk.Label(frame,text='PEREKUP AI PRO',style='Title.TLabel').pack(anchor='w')
    ttk.Label(frame,text='Почтовые уведомления · локальные черновики · отправка продавцам не подключена').pack(anchor='w',pady=(0,12))
    toolbar=ttk.Frame(frame); toolbar.pack(fill='x')
    # Reserve controls before allocating the expanding card/list area. A small
    # screen may reduce those panes, but cannot hide Stop or backup controls.
    footer=ttk.Frame(frame); footer.pack(side='bottom',fill='x')
    cols=('title','source','price','region','paused'); tree=ttk.Treeview(frame,columns=cols,show='headings',height=3 if height<700 else 6)
    for key,label,w in zip(cols,['Автомобиль','Источник','Цена, ₽','Регион','Статус'],[280,120,110,180,120]): tree.heading(key,text=label); tree.column(key,width=w)
    tree.pack(fill='x',pady=8)
    detail_frame=ttk.Frame(frame); detail_frame.pack(fill='both',expand=True)
    details=tk.Text(detail_frame,height=6,wrap='word',font=(family,11)); details.pack(side='left',fill='both',expand=True)
    detail_scroll=ttk.Scrollbar(detail_frame,orient='vertical',command=details.yview); detail_scroll.pack(side='right',fill='y')
    details.configure(state='disabled',yscrollcommand=detail_scroll.set)
    status=tk.StringVar(value='Готово'); ttk.Label(footer,textvariable=status).pack(anchor='w',pady=5)
    def selected():
        x=tree.selection()
        if not x: raise ValueError('Выберите автомобиль')
        return int(x[0])
    def guarded(fn):
        def go():
            try: fn()
            except Exception as e: messagebox.showerror('PEREKUP AI',str(e),parent=root)
        return go
    def refresh(i=None):
        for item in tree.get_children(): tree.delete(item)
        for r in db.all(): tree.insert('', 'end',iid=str(r['id']),values=(r['title'],r['source'],f"{r['price']:,}".replace(',',' '),r['region'],'Пауза' if r['paused'] else 'Открыт'))
        if i and tree.exists(str(i)): tree.selection_set(str(i)); show()
        t=db.next_task(); status.set(f"Следующая задача: {t['kind']} / карточка {t['listing_id']}" if t else 'Очередь пуста')
    def show(event=None):
        try: i=selected()
        except ValueError: return
        with db.db() as c: card=build_deal_card(c,i)
        lines=[render_deal_card(card),'', 'Переписка (статус отправки подтверждается владельцем):']+[f"#{m['id']} {m['role']} / {m['status']}: {m['body']}" for m in db.messages(i)]
        details.configure(state='normal'); details.delete('1.0','end'); details.insert('1.0','\n'.join(lines)); details.configure(state='disabled')
    def ask(label,initial=''):
        v=simpledialog.askstring('PEREKUP AI',label,initialvalue=initial,parent=root)
        if v is None: raise ValueError('Операция отменена')
        return v
    def report(title,body):
        dialog=tk.Toplevel(root); dialog.title(title); dialog.transient(root)
        width=min(850,root.winfo_screenwidth()-80); height=min(600,root.winfo_screenheight()-160)
        dialog.geometry(f'{width}x{height}'); dialog.minsize(400,250)
        ttk.Button(dialog,text='Закрыть',command=dialog.destroy).pack(side='bottom',pady=8)
        container=ttk.Frame(dialog,padding=10); container.pack(fill='both',expand=True)
        text=tk.Text(container,wrap='word',font=(family,11)); text.pack(side='left',fill='both',expand=True)
        scroll=ttk.Scrollbar(container,orient='vertical',command=text.yview); scroll.pack(side='right',fill='y')
        text.configure(yscrollcommand=scroll.set); text.insert('1.0',body); text.configure(state='disabled')
        dialog.bind('<Escape>',lambda event:dialog.destroy()); dialog.grab_set(); text.focus_set()
    def add():
        src=ask('Источник (название площадки)','manual'); eid=ask('ID объявления или постоянная ссылка'); title=ask('Марка, модель, год'); price=int(ask('Цена, рублей')); url=ask('Ссылка (необязательно)'); region=ask('Регион','Волгоград'); seller=ask('Тип продавца','неизвестно'); vin=ask('VIN (необязательно)'); refresh(db.ingest(src,eid,title,price,url,region,seller,vin))
    def calc():
        i=selected(); r=db.get(i); resale=int(ask('Ожидаемая цена быстрой продажи',str(r['resale'] or r['price']))); costs=int(ask('Все расходы, налоги и резерв',str(r['costs'] or 0))); target=int(ask('Минимальная чистая прибыль',str(r['target'] if r['target'] is not None else 100000))); db.set_economics(i,resale,costs,target); refresh(i)
    def record(role):
        i=selected(); db.record_message(i,role,ask('Вставьте фактически полученное/отправленное сообщение')); refresh(i)
    def draft():
        i=selected(); body=ask('Черновик сообщения (не отправляется)'); price=ask('Цена предложения, ₽ (пусто, если вопрос без цены)'); db.draft(i,body,int(price) if price else None); refresh(i)
    def ai():
        nonlocal ai_thread
        i=selected(); r=db.get(i)
        if r['paused']: raise ValueError('Переговоры остановлены')
        use_installed=(data_dir/'local-model'/'install.json').is_file()
        use_bundle=not use_installed and bundle_dir.is_dir()
        if use_installed:
            if not messagebox.askyesno('Локальная текстовая модель','Qwen3.5 4B: качество переговоров ещё не принято. Результат останется черновиком для вашей проверки. Продолжить?',parent=root): return
            model='qwen3.5:4b'
        elif use_bundle:
            if not messagebox.askyesno('Экспериментальный локальный комплект','В этой инженерной версии комплект содержит тестовую модель 0.8B. Её качество переговоров не принято. Запустить проверку вопросного черновика с обязательной проверкой владельцем?',parent=root): return
            model='qwen3.5:0.8b'
        else:
            model=ask('Локальная модель (уже установлена, облако отключено)','qwen3.5:9b')
        history=db.messages(i); status.set('Локальная модель формирует черновик…'); ai_button.config(state='disabled')
        def work():
            nonlocal owned_model
            try:
                if use_installed or use_bundle:
                    if owned_model is None:
                        candidate=(VerifiedModelRuntime(data_dir/'local-model',data_dir/'model-runtime')
                                   if use_installed else BundledRuntime(bundle_dir,data_dir/'model-runtime'))
                        candidate.start(timeout=90)
                        owned_model=candidate
                    result=draft_local(r,history,owned_model.model,backend=owned_model.backend,api_key=owned_model.api_key)
                else: result=draft_local(r,history,model)
                error=None
            except Exception as exc: result=None; error=str(exc)
            def done():
                ai_button.config(state='normal')
                if error: status.set('Модель недоступна'); messagebox.showerror('Локальный ИИ',error); return
                try:
                    current=db.get(i); current_history=db.messages(i)
                    if current!=r or current_history!=history:
                        raise ValueError('Карточка или переписка изменились во время генерации. Сформируйте новый черновик.')
                    body=simpledialog.askstring('Проверка черновика','Проверьте текст перед сохранением. Не отправляется.',initialvalue=result,parent=root)
                    if body:
                        # A Tk modal continues dispatching events. Compare again
                        # after the owner finishes reviewing, inside the write tx.
                        with db.db() as c:
                            current=c.execute('SELECT * FROM listings WHERE id=?',(i,)).fetchone()
                            current_history=[dict(m) for m in c.execute('SELECT * FROM messages WHERE listing_id=? ORDER BY id',(i,))]
                            if dict(current)!=r or current_history!=history:
                                raise ValueError('Данные изменились во время проверки. Сформируйте новый черновик.')
                            db._draft(c,i,body)
                        refresh(i)
                except Exception as e: messagebox.showerror('PEREKUP AI',str(e))
            events.put(('callback',done))
        ai_thread=threading.Thread(target=work,daemon=True); ai_thread.start()
    def install_model():
        nonlocal install_thread
        if install_thread is not None and install_thread.is_alive():
            raise ValueError('Установка модели уже выполняется')
        if ai_thread is not None and ai_thread.is_alive() or owned_model is not None:
            raise ValueError('Установка доступна после завершения работы модели и перезапуска приложения')
        installer=ModelInstaller(data_dir); plan=installer.plan()
        if not plan.can_install:
            report('Установка локальной модели','\n'.join(plan.blockers)); return
        if not messagebox.askyesno('Локальная модель без подписки',
            f'Скачать официальный runtime и Qwen3.5 4B?\nЗагрузка: {plan.download_bytes/1024**3:.1f} ГиБ; нужно свободно {plan.required_free_bytes/1024**3:.1f} ГиБ.\n'
            'Модель текстовая; коммерческое качество переговоров не принято. Скачивание проверяется по закреплённым SHA256 и продолжается после прерывания.',parent=root): return
        install_stop.clear()
        def work():
            last=[0.0]
            def progress(item):
                if time.monotonic()-last[0]>=1 or item.phase=='ready':
                    last[0]=time.monotonic()
                    events.put(('model',f'Модель: {item.phase}; {item.completed/1024**2:.0f} / {item.total/1024**2:.0f} МиБ'))
            try:
                installer.install(install_stop,progress)
                events.put(('model','Локальная текстовая модель установлена. Доступна кнопка «Черновик Qwen». Качество требует проверки.'))
            except InstallCancelled:
                events.put(('model','Скачивание остановлено; проверяемые части сохранены для продолжения.'))
            except Exception:
                events.put(('model','Установка модели остановлена. Проверьте сеть и свободное место; рабочая база не изменена.'))
        install_thread=threading.Thread(target=work,name='perekup-model-install',daemon=True); install_thread.start()
    ttk.Button(toolbar,text='Источники',command=guarded(lambda:mail_service.show(root))).pack(side='left',padx=2)
    ttk.Button(toolbar,text='Локальная модель',command=guarded(install_model)).pack(side='left',padx=2)
    def pause():
        i=selected(); r=db.get(i); db.set_paused(i,not r['paused']); refresh(i)
    def complete():
        t=db.next_task()
        if t and messagebox.askyesno('Очередь',f"Отметить задачу {t['kind']} по карточке {t['listing_id']} выполненной?"): db.finish_task(t['id']); refresh()
    def backup():
        p=filedialog.asksaveasfilename(defaultextension='.sqlite',filetypes=[('SQLite','*.sqlite')]);
        if p: db.backup(p); status.set('Резервная копия сохранена и проверена')
    for label,fn in [('Добавить / обновить',add),('Экономика',calc),('Ответ продавца',lambda:record('seller')),('Моё сообщение',lambda:record('owner')),('Черновик',draft)]: ttk.Button(toolbar,text=label,command=guarded(fn)).pack(side='left',padx=2)
    bar=ttk.Frame(footer); bar.pack(fill='x',pady=6); ai_button=ttk.Button(bar,text='Черновик Qwen',command=guarded(ai)); ai_button.pack(side='left',padx=2)
    for label,fn in [('Пауза / продолжить',pause),('Закрыть задачу',complete),('Резервная копия',backup)]: ttk.Button(bar,text=label,command=guarded(fn)).pack(side='left',padx=2)
    controls=ttk.Frame(footer); controls.pack(fill='x',pady=4)
    def import_file():
        path=filedialog.askopenfilename(parent=root,title='Импорт объявлений',filetypes=[('CSV и JSON','*.csv *.json'),('CSV','*.csv'),('JSON','*.json')])
        if not path: return
        rows=read_import(path)
        if not rows:
            status.set('В файле нет карточек'); return
        is_csv=Path(path).suffix.casefold()=='.csv'
        preview='\n'.join(f"{r.get('title','')[:85]}: {r.get('price','')} ₽" for r in rows[:3]) if is_csv else ''
        if not messagebox.askyesno('Импорт объявлений',f'Строк в файле: {len(rows)}. Продолжить?\n{preview}',parent=root): return
        ids=runtime.import_rows(rows,preserve_missing=is_csv)
        refresh(ids[0] if ids else None); status.set(f'Карточек после импорта: {len(set(ids))}')
    def command():
        result=runtime.command(ask('Команда директору','статус')); refresh(); report('Директор',result)
    def start_worker():
        nonlocal worker_thread
        if worker_thread and worker_thread.is_alive(): return
        runtime.command('запуск'); worker_stop.clear()
        def work():
            while not closing.is_set() and not worker_stop.is_set():
                try:
                    r=runtime.run_once()
                    if r: events.put(('local',r))
                except Exception as e: events.put(('error','Очередь: '+str(e))); break
                worker_stop.wait(0.5 if r else 2)
        worker_thread=threading.Thread(target=work,daemon=True); worker_thread.start(); status.set('Локальная очередь запущена')
    def stop_worker():
        runtime.command('стоп'); worker_stop.set(); status.set('Локальная очередь остановлена')
    def connect_vk(saved=None):
        nonlocal vk_thread
        if closing.is_set(): raise ValueError('Приложение завершается')
        if vk_thread and vk_thread.is_alive(): raise ValueError('ВК уже подключается или работает')
        if saved is None:
            group=int(ask('ID сообщества VK')); owner=int(ask('Ваш личный VK ID'))
            token=simpledialog.askstring('ВКонтакте','Токен сообщества. Сохраняется только шифрованием текущего пользователя Windows.',show='*',parent=root)
            if not token: return
            saved={'group':group,'owner':owner,'token':token}
            vault.save('vk',saved)
        else:
            group=saved['group']; owner=saved['owner']; token=saved['token']
        bot=VKBot(runtime,group,owner,token); vk_stop.clear()
        def work():
            try: bot.run(vk_stop,inbox=inbox,notify_drafts=True)
            except Exception: events.put(('error','ВК остановлен: проверьте сеть, права и настройки Long Poll. Неопределённые отправки не повторяются.'))
            finally: events.put(('vk_end','ВК отключён'))
        vk_thread=threading.Thread(target=work,daemon=True); vk_thread.start(); status.set('ВК: соединение запрошено, не подтверждено')
    def pump():
        if closing.is_set(): return
        changed=False; last=None
        for _ in range(50):
            try: typ,data=events.get_nowait()
            except queue.Empty: break
            if typ=='callback': data(); continue
            if typ=='local': changed=True; last=f"#{data['listing_id']}: {data['reason']}"
            else: last=data
        if changed:
            selection=tree.selection(); refresh(int(selection[0]) if selection else None)
        if last: status.set(last)
        root.after(350,pump)
    def heartbeat():
        if closing.is_set(): return
        result=monitor.sample()
        if not result['persisted'] or result['errors']:
            worker_stop.set(); vk_stop.set()
            try: runtime.command('стоп')
            except Exception: pass
            status.set('Проверка состояния выявила ошибку. Очередь остановлена; требуется проверка журнала.')
        root.after(30000,heartbeat)
    def close():
        if closing.is_set(): return
        closing.set(); worker_stop.set(); vk_stop.set(); mail_service.stop.set(); install_stop.set(); autoru_service.stop.set()
        status.set('Завершение: ожидаем остановки очереди, VK и локальной модели…')
        def disable(widget):
            if isinstance(widget,ttk.Button): widget.configure(state='disabled')
            for child in widget.winfo_children(): disable(child)
        disable(frame)
        deadline=time.monotonic()+100
        next_close_sample=time.monotonic()+30
        def drained():
            nonlocal clean_exit,next_close_sample
            active=any(t is not None and t.is_alive() for t in (worker_thread,vk_thread,ai_thread,mail_service.thread,install_thread,autoru_service.thread))
            if active:
                if time.monotonic()>=next_close_sample:
                    monitor.sample(); next_close_sample=time.monotonic()+30
                if time.monotonic()>=deadline:
                    status.set('Служба ещё завершается. Блокировка данных удерживается; окно закроется после остановки.')
                root.after(100,drained); return
            if not active:
                try:
                    if owned_model is not None: owned_model.stop()
                    runtime.command('стоп')
                    measured=monitor.close(clean=True)
                    clean_exit=measured['clean_shutdown'] is True and measured['sampling_healthy']
                except Exception:
                    clean_exit=False
            root.destroy()
        drained()
    def disconnect_vk():
        vk_stop.set(); vault.delete('vk'); status.set('ВК отключается; защищённый доступ удалён.')
    for label,fn in [('Импорт CSV / JSON',import_file),('Директор',command),('Запустить очередь',start_worker),('Стоп',stop_worker),('Подключить ВК',connect_vk),('Отключить ВК',disconnect_vk)]: ttk.Button(controls,text=label,command=guarded(fn)).pack(side='left',padx=2)
    def seller_offer():
        i=selected(); mid=int(ask('ID исходного сообщения продавца (смотрите переписку)')); price=int(ask('Предложенная продавцом сумма в рублях')); conditions=ask('Условия предложения и что ещё проверить'); desk.offer(i,mid,price,conditions); refresh(i)
    def confirmed_sent():
        i=selected(); drafts=[m for m in db.messages(i) if m['status']=='draft']
        if not drafts: raise ValueError('Нет актуальных черновиков')
        m=drafts[-1]
        if messagebox.askyesno('Подтверждение владельца',f"Вы уже отправили именно этот текст вручную?\n\n{m['body']}"):
            desk.mark_sent(m['id']); refresh(i)
    def market():
        i=selected(); text=ask('Ручной сценарий: цены пяти аналогов через пробел. Независимость и сопоставимость проверяет владелец.'); values=[int(x) for x in text.split()]; result=estimate_market([(str(j),x) for j,x in enumerate(values)])
        if messagebox.askyesno('Сценарная оценка (не подтверждённые цены продаж)',f"Медиана объявлений: {result['asking_median']:,} ₽\nБыстрая продажа (гипотеза): {result['quick_sale']:,} ₽\nИспользовать сценарий как оценку владельца?"):
            costs=int(ask('Все расходы, налоги и резерв')); target=int(ask('Целевая чистая прибыль','100000')); db.set_economics(i,result['quick_sale'],costs,target); refresh(i)
    def repair_quote():
        category=ask('Работа, например покраска двери'); source=ask('Мастер или источник'); price=int(ask('Подтверждённая полная стоимость')); desk.cost(category,source,price); messagebox.showinfo('Расценки',str(desk.cost_summary(category.strip())))
    def kpi():
        d=desk.kpi(); messagebox.showinfo('Фактические записи',f"Карточек: {d['listings']}\nЧерновиков: {d['drafts']}\nОтправлено по данным владельца: {d['sent']}\nОтветов: {d['replies']}\nЦеновых предложений: {d['offers']}")
    def reserve():
        i=selected(); purchase=int(ask('Плановая закупка для резерва капитала, ₽. Это не покупка и не платёж.'))
        capital.reserve(i,purchase); refresh(i)
    def finances():
        d=capital.summary(); messagebox.showinfo('Капитал — планирование',f"Бюджет: {d['budget']:,} ₽\nРезервы (закупка + расходы): {d['reserved']:,} ₽\nДоступно: {d['available']:,} ₽\nПревышение после изменений: {d['overcommitted']:,} ₽")
    def measurements():
        d=monitor.report()
        report('Измерения текущего сеанса',f"Сеанс: {d['run_id']}\nФактически измерено: {d['measured_seconds']:.1f} секунд\nСэмплов: {d['sample_count']}\nОшибок: {d['error_count']}\nПроверок базы: {d['integrity_checks']}\nРазрывов heartbeat: {d['gap_count']}\nТребование 168 часов: {'выполнено для этого измерения' if d['duration_requirement_met'] else 'не выполнено'}\nЭто измерение не подтверждает продуктовую приёмку, Windows, модели или живые интеграции.")
    def restore_copy():
        source=filedialog.askopenfilename(title='Проверить и восстановить резервную копию',filetypes=[('SQLite','*.sqlite')])
        if not source: return
        db.verify_backup(source)
        dest=filedialog.asksaveasfilename(title='Новый файл восстановления (должен отсутствовать)',defaultextension='.sqlite',filetypes=[('SQLite','*.sqlite')])
        if not dest: return
        db.restore_to(source,dest)
        messagebox.showinfo('Восстановление','База восстановлена в новый файл и проверена. Переключение рабочей базы выполняется только при полностью закрытой программе. Текущая база продолжает работать.')
    dealbar=ttk.Frame(footer); dealbar.pack(fill='x',pady=3)
    for label,fn in [('Цена продавца',seller_offer),('Подтвердить отправку',confirmed_sent),('Оценка по аналогам',market),('Мои мастера',repair_quote),('KPI',kpi)]: ttk.Button(dealbar,text=label,command=guarded(fn)).pack(side='left',padx=2)
    moneybar=ttk.Frame(footer); moneybar.pack(fill='x',pady=3)
    for label,fn in [('Резерв капитала',reserve),('Снять резерв',lambda:capital.release(selected())),('Капитал',finances),('Восстановить в новый файл',restore_copy),('Измерения',measurements)]: ttk.Button(moneybar,text=label,command=guarded(fn)).pack(side='left',padx=2)
    tree.bind('<<TreeviewSelect>>',show); root.protocol('WM_DELETE_WINDOW',close); refresh(); root.after(350,pump)
    root.after(0,heartbeat)
    def resume_sources():
        if closing.is_set(): return
        try: mail_service.resume()
        except Exception: status.set('Почта не возобновлена: подключите выделенную папку заново в «Источники».')
        try:
            saved=vault.load('vk')
            if saved is not None: connect_vk(saved)
        except Exception: status.set('ВК не возобновлён: подключите сообщество заново.')
        try: autoru_service.resume()
        except Exception: status.set('Авто.ру API не возобновлён: проверьте выданный доступ в «Источники».')
    root.after(500,resume_sources)
    if recovered:
        root.after(0,lambda:messagebox.showwarning('Безопасное восстановление','Предыдущий сеанс завершился аварийно. База проверена, очередь остановлена. Проверьте журнал и незавершённые действия перед ручным запуском.',parent=root))
    try:
        root.mainloop()
    finally:
        # Also cover root.quit()/mainloop exceptions: workers cannot outlive the
        # data-directory lock held by run_desktop, even outside WM_DELETE_WINDOW.
        closing.set(); worker_stop.set(); vk_stop.set(); mail_service.stop.set(); install_stop.set(); autoru_service.stop.set()
        try:
            for thread in (worker_thread,vk_thread,ai_thread,mail_service.thread,install_thread,autoru_service.thread):
                if thread is not None and thread.ident is not None: thread.join()
            if owned_model is not None: owned_model.stop()
            if not clean_exit:
                try: monitor.close(clean=False)
                except Exception: pass
        finally:
            try: root.destroy()
            except tk.TclError: pass
    return clean_exit
if __name__=='__main__':
    from run import main as entrypoint
    entrypoint()
