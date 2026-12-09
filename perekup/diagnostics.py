"""Side-effect isolated checks shared by source and frozen Windows builds."""
from datetime import datetime, timezone
from contextlib import closing
from pathlib import Path
import platform
import sqlite3
import sys
import tempfile
import tkinter

from perekup.core import Store, economics
from perekup.runtime import Runtime


def self_check():
    with tempfile.TemporaryDirectory(prefix='perekup-self-check-') as directory:
        path = Path(directory) / 'smoke.sqlite'
        store = Store(path)
        Runtime(store)
        listing_id = store.ingest('self-check', 'synthetic-1', 'Синтетическая проверка', 850000)
        store.set_economics(listing_id, 900000, 60000, 100000)
        draft_id = store.draft(listing_id, 'Только локальная проверка', 700000)
        if store.messages(listing_id)[0]['status'] != 'draft':
            raise RuntimeError('Draft state verification failed')
        if economics(900000, 700000, 60000, 100000)['profit'] != 140000:
            raise RuntimeError('Financial verification failed')
        reopened = Store(path)
        if reopened.get(listing_id)['price'] != 850000:
            raise RuntimeError('Persistence verification failed')
        backup = Path(directory) / 'backup.sqlite'
        store.backup(backup)
        with closing(sqlite3.connect(backup)) as connection:
            if connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Backup integrity verification failed')
    return {
        'kind': 'isolated-local-smoke', 'passed': True,
        'at': datetime.now(timezone.utc).isoformat(),
        'platform': platform.platform(), 'python': platform.python_version(),
        'frozen': bool(getattr(sys, 'frozen', False)), 'sqlite': sqlite3.sqlite_version,
        'tcl': tkinter.Tcl().eval('info patchlevel'),
        'checks': ['temporary SQLite', 'draft is not sent', 'integer economics',
                   'reopen persistence', 'backup integrity', 'Tcl runtime'],
        'not_tested': ['Windows GUI', 'models', 'live integrations', 'VK',
                       'installation', '168-hour stability'],
    }


def gui_check(*, timeout_seconds=25):
    """Exercise actual Tk widgets using isolated synthetic data and real lifecycle.

    The caller must enforce an external subprocess deadline: the Tk timer cannot
    interrupt a blocked Tcl/native call. No marketplace, VK, or model is invoked.
    """
    import json
    import socket
    import threading
    import time
    from email.message import EmailMessage
    from tkinter import ttk, simpledialog, messagebox
    from unittest.mock import patch
    from perekup.deals import Desk
    from perekup.soak import Monitor
    from perekup.inbox import Inbox
    from perekup.mailbox import DEFAULT_SENDERS
    from run import run_desktop

    if type(timeout_seconds) not in (int, float) or not 1 <= timeout_seconds <= 120:
        raise ValueError('GUI smoke timeout must be 1–120 seconds')
    checks = []
    failures = []
    geometry = {}
    baseline_threads = set(threading.enumerate())
    original_tk = tkinter.Tk
    root_holder = []
    started = time.monotonic()

    def fail(code):
        if code not in failures: failures.append(code)

    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from descendants(child)

    def require(condition, code):
        if not condition: raise AssertionError(code)

    def button(container, label):
        found = [widget for widget in descendants(container)
                 if isinstance(widget, ttk.Button) and str(widget.cget('text')) == label]
        require(len(found) == 1, 'button_missing_or_duplicate:' + label)
        return found[0]

    def control_text(widget):
        variable = str(widget.cget('textvariable'))
        return str(widget.getvar(variable)) if variable else str(widget.cget('text'))

    def bounds(container):
        container.update_idletasks()
        require(container.winfo_width() > 1 and container.winfo_height() > 1, 'window_not_mapped')
        count = 0
        for widget in descendants(container):
            if isinstance(widget,(ttk.Button,ttk.Label)):
                require(bool(widget.winfo_ismapped()),'control_not_visible:'+widget.winfo_class()+':'+control_text(widget))
            if not widget.winfo_ismapped() or isinstance(widget, tkinter.Toplevel): continue
            parent = widget.master
            if not parent.winfo_ismapped(): continue
            x, y = widget.winfo_x(), widget.winfo_y()
            width, height = widget.winfo_width(), widget.winfo_height()
            require(width > 1 and height > 1, 'collapsed_widget:' + widget.winfo_class())
            require(x >= -1 and y >= -1 and x+width <= parent.winfo_width()+1
                    and y+height <= parent.winfo_height()+1,
                    'widget_outside_parent:' + widget.winfo_class())
            if isinstance(widget, (ttk.Button, ttk.Label)):
                require(width >= widget.winfo_reqwidth() and height >= widget.winfo_reqheight(),
                        'clipped_control:' + widget.winfo_class()+':'+control_text(widget))
            count += 1
        require(container.winfo_rootx() >= 0 and container.winfo_rooty() >= 0
                and container.winfo_rootx()+container.winfo_width() <= container.winfo_screenwidth()
                and container.winfo_rooty()+container.winfo_height() <= container.winfo_screenheight(),
                'window_outside_screen')
        return count

    with tempfile.TemporaryDirectory(prefix='perekup-gui-check-') as directory:
        data_dir = Path(directory)
        store = Store(data_dir/'data.sqlite')
        runtime = Runtime(store)
        desk = Desk(runtime)
        listing = store.ingest('gui-check', 'synthetic-1', 'СИНТЕТИЧЕСКИЙ Solaris GUI', 850000,
                               url='https://example.invalid/synthetic-1', region='Тестовый регион')
        store.set_economics(listing, 900000, 40000, 100000)
        store.record_message(listing, 'seller', 'Отдам за 740000 рублей.', external_id='synthetic-message-1')
        desk.offer(listing, store.messages(listing)[0]['id'], 740000, 'Только синтетическая проверка')
        discovery = store.ingest('gui-check', 'synthetic-2', 'СИНТЕТИЧЕСКИЙ Rio QUEUE', 650000)
        before = store.get(listing)
        # A local synthetic notification exercises the same persisted Inbox used
        # by Sources. Repeating its stable UID must not create another candidate.
        inbox = Inbox(runtime, DEFAULT_SENDERS)
        notification = EmailMessage()
        notification['From'] = 'notify@drom.ru'
        notification['To'] = 'synthetic-owner@example.invalid'
        notification['Subject'] = 'SYNTHETIC GUI notification only'
        candidate_url = 'https://auto.drom.ru/volgograd/toyota/corolla/123456789.html'
        notification.set_content('SYNTHETIC unverified reference\n' + candidate_url)
        raw_notification = notification.as_bytes()
        first_event = inbox.ingest(raw_notification, 'drom', 'gui-synthetic:uidvalidity-1:uid-7')
        repeated_event = inbox.ingest(raw_notification, 'drom', 'gui-synthetic:uidvalidity-1:uid-7')
        require(first_event['status'] == 'accepted' and repeated_event['duplicate'] is True
                and len(first_event['candidate_ids']) == 1
                and repeated_event['candidate_ids'] == first_event['candidate_ids'],
                'synthetic_inbox_uid_not_idempotent')
        with store.db() as connection:
            source_counts = {table: connection.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]
                             for table in ('listings', 'tasks', 'messages')}

        def close_via_protocol():
            if not root_holder: return
            root = root_holder[0]
            try:
                for child in root.winfo_children():
                    if isinstance(child, tkinter.Toplevel): child.destroy()
                command = root.protocol('WM_DELETE_WINDOW')
                require(bool(command), 'close_protocol_not_registered')
                root.tk.call(command)
            except Exception as exc:
                fail(str(exc) if isinstance(exc, AssertionError) else 'close_protocol_exception:' + type(exc).__name__)
                # Failure cleanup stays in the Tk main thread. app.main's finally
                # still drains its workers; CI enforces the outer process deadline.
                try: root.quit()
                except tkinter.TclError: pass

        def protected(action):
            def call():
                try: action()
                except Exception as exc:
                    fail(str(exc) if isinstance(exc, AssertionError) else 'driver_exception:' + type(exc).__name__)
                    close_via_protocol()
            return call

        def verify_queue():
            root = root_holder[0]
            drafts = [message for message in store.messages(discovery) if message['status'] == 'draft']
            if not drafts:
                root.after(100, protected(verify_queue))
                return
            checks.append('real local worker produced a persisted draft')
            require(all(message['status'] != 'sent' for message in store.messages(discovery)), 'draft_marked_sent')
            close_via_protocol()

        def verify_autoru_setup():
            root = root_holder[0]
            sources = [widget for widget in root.winfo_children() if isinstance(widget, tkinter.Toplevel)]
            require(len(sources) == 1, 'sources_window_missing_for_autoru')
            source_dialog = sources[0]
            dialogs = [widget for widget in source_dialog.winfo_children() if isinstance(widget, tkinter.Toplevel)]
            require(len(dialogs) == 1, 'autoru_setup_window_not_open')
            dialog = dialogs[0]
            dialog.update_idletasks()
            frames = [widget for widget in dialog.winfo_children() if isinstance(widget, ttk.Frame)]
            if not dialog.winfo_ismapped() or not frames or not all(widget.winfo_ismapped() for widget in frames):
                root.after(100, protected(verify_autoru_setup))
                return
            geometry['autoru_setup_client'] = [dialog.winfo_width(), dialog.winfo_height()]
            geometry['autoru_setup_origin'] = [dialog.winfo_rootx(), dialog.winfo_rooty()]
            geometry['autoru_setup_controls'] = [
                {'class': widget.winfo_class(), 'text': control_text(widget),
                 'mapped': bool(widget.winfo_ismapped()),
                 'actual': [widget.winfo_x(), widget.winfo_y(), widget.winfo_width(), widget.winfo_height()],
                 'requested': [widget.winfo_reqwidth(), widget.winfo_reqheight()]}
                for widget in descendants(dialog) if isinstance(widget, (ttk.Button, ttk.Label, ttk.Checkbutton))]
            geometry['autoru_setup_widgets_checked'] = bounds(dialog)
            entries = [widget for widget in descendants(dialog) if widget.winfo_class() == 'TEntry']
            require(len(entries) == 2 and all(entry.get() == '' and str(entry.cget('show')) == '*'
                                              for entry in entries), 'autoru_setup_prefilled_or_unmasked_credentials')
            consent = [widget for widget in descendants(dialog) if isinstance(widget, ttk.Checkbutton)]
            require(len(consent) == 1 and consent[0].winfo_ismapped() and consent[0].instate(['!selected']),
                    'autoru_setup_read_permission_not_explicit')
            require(consent[0].winfo_width() >= consent[0].winfo_reqwidth()
                    and consent[0].winfo_height() >= consent[0].winfo_reqheight(), 'autoru_setup_consent_clipped')
            trees = [widget for widget in descendants(dialog) if isinstance(widget, ttk.Treeview)]
            require(len(trees) == 1 and not trees[0].get_children(), 'autoru_setup_invented_rooms')
            previews = [widget for widget in descendants(dialog) if isinstance(widget, tkinter.Text)]
            require(len(previews) == 1 and previews[0].cget('state') == 'disabled'
                    and previews[0].get('1.0', 'end-1c') == '', 'autoru_setup_invented_preview')
            for label in ('Проверить и подключить', 'Просмотр сообщений', 'Сверить и получить страницу', 'Отключить и забыть'):
                require(bool(button(dialog, label).winfo_ismapped()), 'autoru_setup_control_not_visible')
            require(not (data_dir/'secrets').exists() or not any((data_dir/'secrets').rglob('*')),
                    'autoru_setup_configured_credentials')
            checks.append('real Auto.ru read-only setup opened with empty masked credentials and unchecked permission without connecting')
            button(dialog, 'Закрыть').invoke()
            require(not dialog.winfo_exists(), 'autoru_setup_window_did_not_close')
            button(source_dialog, 'Закрыть').invoke()
            require(not source_dialog.winfo_exists(), 'sources_window_did_not_close')
            button(root, 'Запустить очередь').invoke()
            root.after(100, protected(verify_queue))

        def verify_sources():
            root = root_holder[0]
            dialogs = [widget for widget in root.winfo_children() if isinstance(widget, tkinter.Toplevel)]
            require(len(dialogs) == 1, 'sources_window_not_open')
            dialog = dialogs[0]
            dialog.update_idletasks()
            frames = [widget for widget in dialog.winfo_children() if isinstance(widget, ttk.Frame)]
            if not dialog.winfo_ismapped() or not frames or not all(widget.winfo_ismapped() for widget in frames):
                root.after(100, protected(verify_sources))
                return
            geometry['sources_client'] = [dialog.winfo_width(), dialog.winfo_height()]
            geometry['sources_origin'] = [dialog.winfo_rootx(), dialog.winfo_rooty()]
            geometry['sources_controls'] = [
                {'class': widget.winfo_class(), 'text': control_text(widget),
                 'mapped': bool(widget.winfo_ismapped()),
                 'actual': [widget.winfo_x(), widget.winfo_y(), widget.winfo_width(), widget.winfo_height()],
                 'requested': [widget.winfo_reqwidth(), widget.winfo_reqheight()]}
                for widget in descendants(dialog) if isinstance(widget, (ttk.Button, ttk.Label))]
            geometry['sources_widgets_checked'] = bounds(dialog)
            trees = [widget for widget in descendants(dialog) if isinstance(widget, ttk.Treeview)]
            require(len(trees) == 1 and tuple(trees[0].cget('columns')) == ('source', 'id', 'state'),
                    'sources_candidate_columns_missing_or_fake_price')
            tree = trees[0]
            rows = tree.get_children()
            require(len(rows) == 1 and bool(tree.bbox(rows[0])), 'sources_candidate_not_single_visible_row')
            values = tuple(tree.item(rows[0], 'values'))
            require(values == ('drom', '123456789', 'Цена и источник не подтверждены'),
                    'sources_candidate_not_marked_unverified')
            candidates = inbox.candidates()
            require(len(candidates) == 1 and candidates[0]['status'] == 'unverified'
                    and candidates[0]['url'] == candidate_url and 'price' not in candidates[0],
                    'sources_candidate_became_priced_listing')
            with store.db() as connection:
                require(all(connection.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] == count
                            for table, count in source_counts.items()), 'sources_created_listing_task_or_message')
                require(connection.execute('SELECT COUNT(*) FROM notification_events').fetchone()[0] == 1,
                        'sources_duplicated_notification_event')
            require(not (data_dir/'secrets').exists() or not any((data_dir/'secrets').rglob('*')),
                    'sources_configured_credentials')
            for entry in descendants(dialog):
                if isinstance(entry, ttk.Entry) and entry.winfo_class() == 'TEntry':
                    if str(entry.grid_info().get('row')) in ('1', '2'):
                        require(entry.get() == '', 'sources_prefilled_credentials')
            # Setup fields and connect buttons are observed, never submitted.
            for label in ('Подключить почту', 'Отключить и забыть', 'Обновить список'):
                require(bool(button(dialog, label).winfo_ismapped()), 'sources_setup_control_not_visible')
            checks.append('real Sources window showed one unverified candidate after duplicate synthetic UID without fake price')
            checks.append('Sources controls fit measured bounds without configuring credentials or connecting')
            button(dialog, 'API Авто.ру').invoke()
            root.after(100, protected(verify_autoru_setup))

        def verify_director():
            root = root_holder[0]
            dialogs = [widget for widget in root.winfo_children() if isinstance(widget, tkinter.Toplevel)]
            require(len(dialogs) == 1, 'director_report_not_open')
            dialog = dialogs[0]
            texts = [widget for widget in descendants(dialog) if isinstance(widget, tkinter.Text)]
            scrolls = [widget for widget in descendants(dialog) if isinstance(widget, ttk.Scrollbar)]
            require(len(texts) == 1 and bool(scrolls), 'director_report_not_scrollable')
            require(bool(texts[0].cget('yscrollcommand')) and texts[0].cget('state') == 'disabled',
                    'director_report_missing_readonly_scroll')
            body = texts[0].get('1.0', 'end-1c')
            require('СИНТЕТИЧЕСКИЙ Solaris GUI' in body and '740 000' in body,
                    'director_report_missing_deal_evidence')
            geometry['director_client'] = [dialog.winfo_width(), dialog.winfo_height()]
            geometry['director_origin'] = [dialog.winfo_rootx(),dialog.winfo_rooty()]
            geometry['director_widgets_checked'] = bounds(dialog)
            require(dialog.winfo_width() <= 850 and dialog.winfo_height() <= 600, 'director_report_unbounded')
            checks.append('real director command opened bounded scrollable deal report')
            button(dialog, 'Закрыть').invoke()
            require(root.grab_current() is None, 'director_grab_not_released')
            button(root, 'Источники').invoke()
            root.after(100, protected(verify_sources))

        def verify_card():
            root = root_holder[0]
            texts = [widget for widget in descendants(root) if isinstance(widget, tkinter.Text)]
            require(len(texts) == 1, 'main_card_text_missing')
            body = texts[0].get('1.0', 'end-1c')
            require('СИНТЕТИЧЕСКИЙ Solaris GUI' in body and '740 000' in body and '760 000' in body,
                    'selected_card_missing_price_or_ceiling')
            require(texts[0].cget('state') == 'disabled' and bool(texts[0].cget('yscrollcommand')),
                    'main_card_not_readonly_scrollable')
            checks.append('selected tree row rendered seller price and capital ceiling')
            button(root, 'Директор').invoke()
            root.after(100, protected(verify_director))

        def first_stage():
            root = root_holder[0]
            root.update_idletasks()
            # Tk may service timers during initial widget construction. Wait for
            # the real close handler and native map event before inspecting UI.
            # The independent driver deadline still catches a window never shown.
            if not root.winfo_ismapped() or not root.protocol('WM_DELETE_WINDOW'):
                root.after(100, protected(first_stage))
                return
            geometry['main_client'] = [root.winfo_width(), root.winfo_height()]
            geometry['main_origin'] = [root.winfo_rootx(),root.winfo_rooty()]
            geometry['screen'] = [root.winfo_screenwidth(), root.winfo_screenheight()]
            geometry['tcl'] = root.tk.eval('info patchlevel')
            geometry['controls'] = [
                {'class': widget.winfo_class(), 'text': control_text(widget),
                 'mapped': bool(widget.winfo_ismapped()),
                 'actual': [widget.winfo_x(), widget.winfo_y(), widget.winfo_width(), widget.winfo_height()],
                 'requested': [widget.winfo_reqwidth(), widget.winfo_reqheight()],
                 'parent': str(widget.master)}
                for widget in descendants(root) if isinstance(widget, (ttk.Button, ttk.Label))]
            geometry['frames'] = [
                {'path': str(widget), 'mapped': bool(widget.winfo_ismapped()),
                 'actual': [widget.winfo_width(), widget.winfo_height()]}
                for widget in root.winfo_children() if isinstance(widget, ttk.Frame)]
            # Windows maps the top-level before delivering native child map
            # events. Yield to the event loop; update_idletasks alone cannot
            # deliver them. Never skip visibility assertions once content maps.
            if not geometry['frames'] or not all(item['mapped'] for item in geometry['frames']):
                root.after(100, protected(first_stage))
                return
            geometry['main_widgets_checked'] = bounds(root)
            checks.append('actual mapped Tk window and controls fit measured bounds')
            trees = [widget for widget in descendants(root) if isinstance(widget, ttk.Treeview)]
            require(len(trees) == 1 and trees[0].exists(str(listing)), 'synthetic_tree_row_missing')
            trees[0].selection_set(str(listing))
            trees[0].event_generate('<<TreeviewSelect>>')
            root.after(100, protected(verify_card))

        def factory(*args, **kwargs):
            root = original_tk(*args, **kwargs)
            root_holder.append(root)
            def callback_error(exc_type, value, traceback):
                fail('tk_callback_exception:' + exc_type.__name__)
                close_via_protocol()
            root.report_callback_exception = callback_error
            root.after(150, protected(first_stage))
            def timeout():
                fail('gui_driver_timeout')
                close_via_protocol()
            root.after(int(timeout_seconds*1000), timeout)
            return root

        def unexpected_messagebox(*args, **kwargs):
            fail('unexpected_messagebox')
            raise AssertionError('unexpected_messagebox')

        def unexpected_network(*args, **kwargs):
            fail('unexpected_network_access')
            raise AssertionError('unexpected_network_access')

        try:
            # Exercise the actual UI/backends, supplying deterministic owner input
            # and rejecting any accidental external connection at the socket boundary.
            with patch.object(tkinter, 'Tk', factory), \
                    patch.object(socket, 'create_connection', unexpected_network), \
                    patch.object(socket.socket, 'connect', unexpected_network), \
                    patch.object(simpledialog, 'askstring', return_value='сделка 1'), \
                    patch.object(messagebox, 'showerror', unexpected_messagebox), \
                    patch.object(messagebox, 'showwarning', unexpected_messagebox), \
                    patch.object(messagebox, 'showinfo', unexpected_messagebox):
                clean = run_desktop(data_dir=data_dir)
            require(clean is True, 'app_did_not_report_clean_shutdown')
            require('real local worker produced a persisted draft' in checks, 'gui_driver_did_not_complete')
            require('real Sources window showed one unverified candidate after duplicate synthetic UID without fake price' in checks,
                    'gui_sources_driver_did_not_complete')
            require('real Auto.ru read-only setup opened with empty masked credentials and unchecked permission without connecting' in checks,
                    'gui_autoru_setup_driver_did_not_complete')
            marker = json.loads((data_dir/'session.json').read_text(encoding='utf-8'))
            require(marker['status'] == 'clean', 'session_marker_not_clean')
            checks.append('real WM_DELETE_WINDOW drained workers and wrote clean session marker')
            require(not [thread for thread in threading.enumerate()
                         if thread not in baseline_threads and thread.is_alive()], 'child_thread_not_drained')
            reopened = Store(data_dir/'data.sqlite')
            require(reopened.get(listing) == before, 'synthetic_listing_changed')
            Store.verify_backup(data_dir/'data.sqlite')
            reports = Monitor.reports(reopened)
            require(len(reports) == 1 and reports[0]['clean_shutdown'] is True,
                    'gui_measurement_session_not_closed')
            require(reports[0]['duration_requirement_met'] is False, 'brief_smoke_claimed_168_hours')
            checks.append('reopened synthetic data and brief measurement persisted intact')
        except Exception as exc:
            fail(str(exc) if isinstance(exc, AssertionError) else 'gui_check_exception:' + type(exc).__name__)

    return {'kind': 'isolated-actual-gui-smoke', 'passed': not failures,
            'product_acceptance': False, 'at': datetime.now(timezone.utc).isoformat(),
            'platform': platform.platform(), 'python': platform.python_version(),
            'frozen': bool(getattr(sys, 'frozen', False)), 'sqlite': sqlite3.sqlite_version,
            'elapsed_seconds': time.monotonic()-started, 'synthetic_data_only': True,
            'checks': checks, 'failures': failures, 'geometry': geometry,
            'not_tested': ['visual design acceptance', 'Windows 10/11 and DPI matrix',
                           'real owner database', 'real marketplace integrations', 'VK',
                           'models and negotiation quality', 'voice and vision',
                           'installation and upgrade', '168-hour stability'],
            'outer_subprocess_timeout_required': True}
