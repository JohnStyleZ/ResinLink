"""Open a LAN camera with a bounded RTSP transport fallback."""
import os
import threading


_open_lock = threading.Lock()


def open_camera(url, stop, cv2, transports=None):
    """Return (capture, first frame, transport). Each transport is tried once."""
    failures = []
    if transports is None:
        transports = ('udp', 'tcp') if url.lower().startswith('rtsp://') else (None,)
    for transport in transports:
        if stop.is_set():
            break
        capture = None
        try:
            # OpenCV reads this process-wide option when opening the capture.
            with _open_lock:
                previous = os.environ.get('OPENCV_FFMPEG_CAPTURE_OPTIONS')
                try:
                    if transport:
                        os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = 'rtsp_transport;' + transport
                    capture = cv2.VideoCapture(url, cv2.CAP_FFMPEG, [
                        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 12000,
                        cv2.CAP_PROP_READ_TIMEOUT_MSEC, 4000])
                finally:
                    if previous is None:
                        os.environ.pop('OPENCV_FFMPEG_CAPTURE_OPTIONS', None)
                    else:
                        os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = previous
            if capture.isOpened():
                ok, frame = capture.read()
                if ok and frame is not None and not stop.is_set():
                    return capture, frame, transport
                failures.append(f'{transport or "stream"}: no video frame')
            else:
                failures.append(f'{transport or "stream"}: connection failed')
        except Exception:
            failures.append(f'{transport or "stream"}: decoder or connection error')
        if capture is not None:
            capture.release()
    if stop.is_set():
        raise RuntimeError('Camera stopped')
    raise RuntimeError('Local camera unavailable (' + '; '.join(failures) + '). '
                       'Close other camera viewers and check LAN access to port 554. '
                       'If the printer has exhausted its camera sessions, power-cycle it when idle.')
