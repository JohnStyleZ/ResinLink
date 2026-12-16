"""Read-only ELEGOO cloud check from the command line.

Signs in (cached tokens, or ELEGOO_EMAIL / ELEGOO_PASSWORD environment variables), lists
the account's printers and sends only read-only queries (Cmd 0, 1, 2, 136, 144).
It never moves the printer or changes any state. Tokens are cached in the ResinLink
app-data folder (or --data-dir).
"""
import argparse
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import resinlink_cloud as cloud  # noqa: E402
import resinlink_rtm as rtm  # noqa: E402


def default_data_dir():
    base = os.environ.get('LOCALAPPDATA') or str(Path.home() / '.local' / 'share')
    return Path(base) / 'ResinLink' / 'data'


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read-only ELEGOO cloud smoke test')
    parser.add_argument('--data-dir', type=Path, default=default_data_dir())
    parser.add_argument('--files', action='store_true', help='also list the first page of /local')
    args = parser.parse_args(argv)
    problem = rtm.runtime_problem()
    if problem:
        print(problem)
        return 2
    matrix = cloud.MatrixClient(cloud.SessionStore(args.data_dir / cloud.SESSION_FILE))
    if matrix.signed_in:
        try:
            matrix.restore()
            print('Restored cached session for', matrix.email or 'account', '(no password used)')
        except cloud.CloudAuthError as error:
            print('Cached session rejected:', error)
    if not matrix.signed_in:
        email, password = os.environ.get('ELEGOO_EMAIL'), os.environ.get('ELEGOO_PASSWORD')
        if not (email and password):
            print('Set ELEGOO_EMAIL and ELEGOO_PASSWORD, or sign in once from the app.')
            return 2
        matrix.login(email, password)
        print('Signed in as', email)
    printers = matrix.printers()
    for p in printers:
        print(f'Printer: {p.name} ({p.model}) serial {p.serial[:8]}…')
    if not printers:
        print('No printers are bound to this account.')
        return 1
    printer = printers[0]
    link = rtm.open_link(matrix, printer, on_state=lambda state, text: print('[link]', text), keep_open=False)
    try:
        status = link.request(cloud.query(cloud.STATUS, printer.model))['Data']
        job = link.request(cloud.query(cloud.PRINT_STATUS, printer.model))['Data']
        attrs = link.request(cloud.query(cloud.ATTRIBUTES, printer.model))['Data']
        summary = cloud.summarize_status(status, job, attrs)
        print(f"Z position: {summary['z']:.2f} mm | light {'on' if summary['light_on'] else 'off'} | firmware {summary['firmware']}")
        print(f"Print: {'active ' + summary['file'] if summary['printing'] else 'idle'} | exposure {summary['normal_exposure_s']:.3f} s")
        history = link.request(cloud.query(cloud.HISTORY_LIST, printer.model))['Data']
        print('History records:', len(history.get('HistoryList') or []))
        if args.files:
            roots = link.request(cloud.file_list('/', machine_type=printer.model))['Data'].get('FileList') or []
            for r in roots:
                print(f"Storage {r.get('Name')}: {r.get('TotalNumber', '?')} files")
            page = link.request(cloud.file_list('/local', 1, 5, printer.model))['Data'].get('FileList') or []
            print('First files:', ', '.join(f['Name'].rsplit('/', 1)[-1] for f in page))
    finally:
        link.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
