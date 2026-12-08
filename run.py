"""Desktop entry point; self-check never opens the owner's database or a network socket."""
import argparse
import json
from pathlib import Path


def run_desktop(desktop_main=None, data_dir=None):
    from perekup.lifecycle import Session, default_data_dir
    from perekup.core import Store
    from perekup.runtime import Runtime
    directory = Path(data_dir).resolve() if data_dir is not None else default_data_dir()
    with Session(directory) as session:
        database = directory/'data.sqlite'
        if database.exists():
            Store.verify_backup(database)
        runtime = Runtime(Store(database))
        session.pause_after_recovery(runtime)
        if desktop_main is None:
            from perekup.app import main as desktop_main
        drained = desktop_main(data_dir=directory, recovered=session.recovered)
        if drained is True:
            session.mark_clean()
        return drained is True


def main():
    parser = argparse.ArgumentParser(description='PEREKUP AI PRO')
    checks=parser.add_mutually_exclusive_group()
    checks.add_argument('--self-check', type=Path, metavar='REPORT_JSON',
                        help='Run isolated local smoke checks and write a JSON report')
    checks.add_argument('--gui-check',type=Path,metavar='REPORT_JSON',
                        help='Run an isolated actual GUI scenario and write a JSON report')
    args = parser.parse_args()
    if args.gui_check is not None:
        from perekup.diagnostics import gui_check
        report=gui_check()
        with args.gui_check.open('x',encoding='utf-8') as output:
            json.dump(report,output,ensure_ascii=False,indent=2)
        return 0 if report['passed'] else 2
    if args.self_check is not None:
        from perekup.diagnostics import self_check
        report = self_check()
        with args.self_check.open('x', encoding='utf-8') as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
        return
    from perekup.lifecycle import AlreadyRunning
    try:
        return 0 if run_desktop() else 2
    except AlreadyRunning as exc:
        message=str(exc)
        code=1
    except Exception:
        # Do not log database contents, credentials or model prompts in a frozen
        # crash report. Session remains dirty and the database is not reset.
        message='Безопасный запуск не завершён. Данные не удалены. Требуется проверить доступ к папке данных и целостность базы. Не заменяйте рабочую базу пустой.'
        code=2
    import tkinter as tk
    from tkinter import messagebox
    root=tk.Tk(); root.withdraw()
    try: messagebox.showerror('PEREKUP AI PRO',message,parent=root)
    finally: root.destroy()
    return code


if __name__ == '__main__':
    raise SystemExit(main())
