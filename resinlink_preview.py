"""Bounded reads of existing slice thumbnails; no layers are decrypted or rendered."""
import struct
import io
from pathlib import Path

import resinlink_core as core

MAX_PIXELS = 1024 * 1024
MAX_IMAGE_BYTES = 2 * 1024 * 1024


def decode_rgb15_rle(encoded, width, height):
    if not (1 <= width <= 1024 and 1 <= height <= 1024 and width * height <= MAX_PIXELS):
        raise ValueError('Invalid thumbnail dimensions.')
    pixels = bytearray()
    position = 0
    expected = width * height
    while position < len(encoded):
        if position + 2 > len(encoded):
            raise ValueError('Truncated thumbnail color.')
        value = struct.unpack_from('<H', encoded, position)[0]
        position += 2
        count = 1
        if value & 0x20:
            if position + 2 > len(encoded):
                raise ValueError('Truncated thumbnail run.')
            count = (struct.unpack_from('<H', encoded, position)[0] & 0xfff) + 1
            position += 2
        if len(pixels) // 3 + count > expected:
            raise ValueError('Thumbnail run exceeds image dimensions.')
        rgb = bytes((((value >> 11) & 31) * 255 // 31,
                     ((value >> 6) & 31) * 255 // 31, (value & 31) * 255 // 31))
        pixels.extend(rgb * count)
    if len(pixels) != expected * 3:
        raise ValueError('Incomplete thumbnail.')
    return width, height, bytes(pixels)


def read_preview(reader, size, suffix):
    header = reader(0, min(size, 96))
    if suffix.lower() == '.goo':
        # GOO's common header places its fixed RGB565-BE previews after 194 bytes.
        width, height, offset = 290, 290, 194 + 116 * 116 * 2 + 2
        if size < offset + width * height * 2:
            raise ValueError('GOO preview is unavailable.')
        if header[:4] not in (b'V3.0', b'V4.0', b'V5.0', b'V5.1', b'V5.2'):
            raise ValueError('Unsupported GOO version.')
        raw = reader(offset, width * height * 2)
        rgb = bytearray()
        for (color,) in struct.iter_unpack('>H', raw):
            rgb.extend((((color >> 11) & 31) * 255 // 31,
                        ((color >> 5) & 63) * 255 // 63, (color & 31) * 255 // 31))
        return width, height, bytes(rgb)
    if len(header) < 80:
        raise ValueError('Slice header is too short.')
    magic = struct.unpack_from('<I', header)[0]
    if magic == 0x12FD0107:
        settings_size, settings_offset = struct.unpack_from('<II', header, 4)
        if settings_offset < 32 or not 64 <= settings_size <= 65536:
            raise ValueError('Unsupported CTB settings header.')
        # Preview data immediately follows the settings block in this container.
        preview_offset = settings_offset + settings_size
    elif magic == 0x12FD0086:
        preview_offset = struct.unpack_from('<I', header, 60)[0]
    else:
        raise ValueError('No supported embedded thumbnail found.')
    if not 16 <= preview_offset <= min(size-16, 2*1024*1024):
        raise ValueError('Invalid thumbnail header offset.')
    description = reader(preview_offset, 16)
    width, height, image_offset, length = struct.unpack('<4I', description)
    if not (1 <= width <= 1024 and 1 <= height <= 1024 and width*height <= MAX_PIXELS):
        raise ValueError('Invalid thumbnail dimensions.')
    if (length == 0 or length > MAX_IMAGE_BYTES or length % 2 or image_offset < preview_offset+16
            or image_offset > preview_offset+64 or image_offset+length > size):
        raise ValueError('Invalid thumbnail data bounds.')
    return decode_rgb15_rle(reader(image_offset, length), width, height)


def local_preview(path, printer=None, entry=None):
    path = Path(path)
    size = path.stat().st_size
    with path.open('rb') as stream:
        def read(offset, count):
            if offset < 0 or count < 1 or count > MAX_IMAGE_BYTES or offset+count > size:
                raise ValueError('Invalid preview read.')
            stream.seek(offset)
            value = stream.read(count)
            if len(value) != count:
                raise IOError('Slice changed while reading its preview.')
            return value
        try:
            return read_preview(read, size, path.suffix)
        except (ValueError, IOError):
            if not printer or not entry or entry.get('size') != size:
                raise
            signature=container_signature(read,size)
            remote_signature=printer_signature(printer,entry)
            if signature!=remote_signature:
                raise ValueError('Local file does not match this printer thumbnail.')
            return printer_bitmap(printer,entry)


def container_signature(reader,size):
    import hashlib
    header=reader(0,min(48,size))
    if len(header)<48 or struct.unpack_from('<I',header)[0]!=0x12FD0107:
        raise ValueError('No matching thumbnail identifier.')
    length,offset=struct.unpack_from('<II',header,20)
    if not 16<=length<=64 or offset<48 or offset+length>size:
        raise ValueError('Invalid slice signature bounds.')
    return hashlib.sha256(header+reader(offset,length)).digest()


def printer_signature(printer,entry):
    size=entry['size']
    url=core.remote_url(printer,entry['name'],entry.get('volume','internal'),entry.get('directory',''))
    with core.http_session() as session:
        def read(offset,count):
            with session.get(url,headers={'Range':f'bytes={offset}-{offset+count-1}'},timeout=(3,5),stream=True,allow_redirects=False) as r:
                if r.status_code!=206 or r.headers.get('Content-Range')!=f'bytes {offset}-{offset+count-1}/{size}' or int(r.headers.get('Content-Length',-1))!=count:
                    raise IOError('Cannot match printer thumbnail to local file.')
                result=r.raw.read(count+1)
                if len(result)!=count:raise IOError('Invalid thumbnail signature response size.')
                return result
        return container_signature(read,size)


def printer_bitmap(printer,entry):
    if 'saturn 4 ultra 16k' not in printer.model.casefold():
        raise ValueError('Printer thumbnail cache is not configured for this model.')
    name=core.slice_name(entry['name'])
    thumb=Path(name).stem+'_'+Path(name).suffix.lstrip('.').lower()+'.bmp'
    from urllib.parse import quote
    url=printer.base+'/media/mmcblk0p1/file_info/'+quote(thumb,safe='')
    data=bytearray()
    with core.http_session() as session:
        with session.get(url,stream=True,timeout=(3,5),allow_redirects=False) as response:
            if response.status_code!=200:
                raise ValueError('Printer has no cached thumbnail for this file.')
            for block in response.iter_content(65536):
                data.extend(block)
                if len(data)>MAX_IMAGE_BYTES:
                    raise ValueError('Printer thumbnail is too large.')
    if not data.startswith(b'BM'):
        raise ValueError('Printer did not return a bitmap thumbnail.')
    from PIL import Image
    with Image.open(io.BytesIO(data)) as image:
        width,height=image.size
        if width>1024 or height>1024 or width*height>MAX_PIXELS:
            raise ValueError('Printer thumbnail dimensions exceed limits.')
        return width,height,image.convert('RGB').tobytes()


def printer_preview(printer, entry):
    if not entry.get('downloadable') or not entry.get('size'):
        raise ValueError('Preview unavailable for this printer file.')
    size = int(entry['size'])
    url = core.remote_url(printer, entry['name'], entry.get('volume', 'internal'), entry.get('directory', ''))
    with core.http_session() as session:
        def read(offset, count):
            if offset < 0 or count < 1 or count > MAX_IMAGE_BYTES or offset+count > size:
                raise ValueError('Invalid preview read.')
            end = offset+count-1
            with session.get(url, headers={'Range': f'bytes={offset}-{end}'}, timeout=(3,5), stream=True, allow_redirects=False) as response:
                if response.status_code != 206 or response.headers.get('Content-Range') != f'bytes {offset}-{end}/{size}':
                    raise IOError('Printer did not honor the thumbnail byte range.')
                if response.headers.get('Etag') != f'"{entry["modified"]}.{size}"':
                    raise IOError('File changed. Refresh printer files.')
                if int(response.headers.get('Content-Length', -1)) != count:
                    raise IOError('Unexpected thumbnail response size.')
                value = bytearray()
                for block in response.iter_content(min(count,65536)):
                    value.extend(block)
                    if len(value) > count:
                        raise IOError('Thumbnail response exceeds bounds.')
                if len(value) != count:
                    raise IOError('Incomplete thumbnail response.')
                return bytes(value)
        try:
            return read_preview(read, size, Path(entry['name']).suffix)
        except (ValueError, IOError):
            return printer_bitmap(printer,entry)
