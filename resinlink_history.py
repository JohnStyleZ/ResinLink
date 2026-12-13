"""Read-only SDCP history plus exact-name lookup of files still on a printer."""
import json
import math
from pathlib import Path, PurePosixPath
import time

import resinlink_core as core


def number(value, default=0):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else default


def normalize(detail, task_id):
    raw = str(detail.get('TaskName') or '')
    name = PurePosixPath(raw.replace('\\', '/')).name
    info = detail.get('SliceInformation')
    info = info if isinstance(info, dict) else {}
    return {'id': task_id, 'name': name or task_id, 'original_path': raw,
            'started': number(detail.get('BeginTime')), 'ended': number(detail.get('EndTime')),
            'status': {1: 'Completed', 2: 'Failed', 3: 'Stopped'}.get(detail.get('TaskStatus'), 'Other'),
            'printed_layers': int(number(detail.get('AlreadyPrintLayer'))),
            'total_layers': int(number(info.get('total_layer_numbers'))),
            'slice': info, 'error': detail.get('ErrorStatusReason', 0),
            'thumbnail': detail.get('Thumbnail') if isinstance(detail.get('Thumbnail'), str) else ''}


def history_preview(printer, row):
    """Fetch only the printer-provided thumbnail from that same printer."""
    import io
    from urllib.parse import urljoin, urlsplit
    from PIL import Image
    raw = row.get('thumbnail')
    if not raw:
        raise ValueError('This history record has no thumbnail. Refresh history to check again.')
    url = urljoin(printer.base+'/', raw)
    parsed = urlsplit(url)
    if (parsed.scheme != 'http' or parsed.hostname != printer.ip or parsed.port != 3030
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError('History thumbnail must belong to this printer. Refresh history after an IP change.')
    maximum = 2*1024*1024
    with core.http_session() as session:
        with session.get(url, stream=True, timeout=(3, 5), allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError('Recorded thumbnail is no longer available.')
            data = bytearray()
            for block in response.iter_content(65536):
                data.extend(block)
                if len(data) > maximum:
                    raise ValueError('History thumbnail exceeds the preview size limit.')
    with Image.open(io.BytesIO(data)) as image:
        if not (1 <= image.width <= 1024 and 1 <= image.height <= 1024):
            raise ValueError('History thumbnail dimensions exceed the preview limit.')
        return image.width, image.height, image.convert('RGB').tobytes()


def fetch_history(printer, cache_path):
    with core.SDCP(printer, timeout=6) as client:
        result = client.request(320, {})
        ids = result.get('HistoryData')
        if not isinstance(ids, list):
            raise RuntimeError('Printer returned an invalid history list.')
        if any(not isinstance(value, str) or not 1 <= len(value) <= 128 for value in ids):
            raise RuntimeError('Printer returned an invalid history task ID.')
        ids = list(dict.fromkeys(ids))[:2000]
        details = {}
        for offset in range(0, len(ids), 10):
            batch = ids[offset:offset+10]
            response = client.request(321, {'Id': batch})
            rows = response.get('HistoryDetailList')
            if not isinstance(rows, list):
                raise RuntimeError('Printer did not return the requested history details.')
            for detail in rows:
                if isinstance(detail, dict) and detail.get('TaskId') in batch:
                    task_id = detail['TaskId']
                    details[task_id] = normalize(detail, task_id)
    rows = [details.get(task_id, normalize({}, task_id)) for task_id in ids]
    rows.sort(key=lambda row: row['started'], reverse=True)
    data = {'board': printer.board, 'updated': time.time(), 'rows': rows}
    path = Path(cache_path); path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2), encoding='utf-8')
    temporary.replace(path)
    return data


def read_cache(path, board):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if data.get('board') == board and isinstance(data.get('rows'), list):
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {'board': board, 'updated': None, 'rows': []}


def locate_history_file(printer, row):
    # A history filename is a search key, never an arbitrary filesystem path.
    name = core.slice_name(row['name'])
    raw = row.get('original_path', '')
    usb = core.volume_root(printer, 'usb')
    volume = 'usb' if raw.startswith('/usb/') or (usb and raw.startswith(usb)) else 'internal'
    root = core.protocol_root(volume) if raw.startswith(('/local/', '/usb/')) else core.volume_root(printer, volume)
    directory = ''
    if root and raw.startswith(root):
        relative = str(PurePosixPath(raw[len(root):]).parent)
        if relative != '.':
            directory = core.relative_dir(relative)
    files, _ = core.list_files(printer, volume, directory)
    matches = [entry for entry in files if not entry.get('is_dir') and entry['name'] == name]
    if len(matches) != 1:
        raise FileNotFoundError('The historical file is no longer at its recorded location. It may have been renamed, moved or deleted. Find a PC copy or browse printer storage.')
    return matches[0]
