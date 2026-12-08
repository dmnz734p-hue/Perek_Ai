"""Desktop entry point; self-check never opens the owner's database or a network socket."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description='PEREKUP AI PRO')
    parser.add_argument('--self-check', type=Path, metavar='REPORT_JSON',
                        help='Run isolated local smoke checks and write a JSON report')
    args = parser.parse_args()
    if args.self_check is not None:
        from perekup.diagnostics import self_check
        report = self_check()
        with args.self_check.open('x', encoding='utf-8') as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
        return
    from perekup.app import main as desktop_main
    desktop_main()


if __name__ == '__main__':
    main()
