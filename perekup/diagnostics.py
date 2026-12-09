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
    import threading
    import time
    from tkinter import ttk, simpledialog, messagebox
    from unittest.mock import patch
    from perekup.deals import Desk
    from perekup.soak import Monitor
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

    def bounds(container):
        container.update_idletasks()
        require(container.winfo_width() > 1 and container.winfo_height() > 1, 'window_not_mapped')
        count = 0
        for widget in descendants(container):
            if isinstance(widget,(ttk.Button,ttk.Label)):
                require(bool(widget.winfo_ismapped()),'control_not_visible:'+widget.winfo_class()+':'+str(widget.cget('text')))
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
                        'clipped_control:' + widget.winfo_class()+':'+str(widget.cget('text')))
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
            button(root, 'Запустить очередь').invoke()
            root.after(100, protected(verify_queue))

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
                {'class': widget.winfo_class(), 'text': str(widget.cget('text')),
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

        try:
            # No UI/backend function is replaced with a stub: only deterministic
            # owner input and failure-dialog interception are provided to the UI.
            with patch.object(tkinter, 'Tk', factory), \
                    patch.object(simpledialog, 'askstring', return_value='сделка 1'), \
                    patch.object(messagebox, 'showerror', unexpected_messagebox), \
                    patch.object(messagebox, 'showwarning', unexpected_messagebox), \
                    patch.object(messagebox, 'showinfo', unexpected_messagebox):
                clean = run_desktop(data_dir=data_dir)
            require(clean is True, 'app_did_not_report_clean_shutdown')
            require('real local worker produced a persisted draft' in checks, 'gui_driver_did_not_complete')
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
