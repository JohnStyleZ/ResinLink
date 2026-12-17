import os
import threading
import unittest
from unittest.mock import patch

from resinlink_lan_camera import open_camera


class Capture:
    def __init__(self, opened, frame=None):
        self.opened, self.frame, self.released = opened, frame, False

    def isOpened(self):
        return self.opened

    def read(self):
        return self.frame is not None, self.frame

    def release(self):
        self.released = True


class CameraTests(unittest.TestCase):
    def test_fallback_releases_failed_capture_and_restores_options(self):
        first, second = Capture(True), Capture(True, object())
        options = []

        class Cv:
            CAP_FFMPEG = CAP_PROP_OPEN_TIMEOUT_MSEC = CAP_PROP_READ_TIMEOUT_MSEC = 1

            @staticmethod
            def VideoCapture(*args):
                options.append(os.environ.get('OPENCV_FFMPEG_CAPTURE_OPTIONS'))
                return first if len(options) == 1 else second

        with patch.dict(os.environ, {'OPENCV_FFMPEG_CAPTURE_OPTIONS': 'previous'}):
            capture, frame, transport = open_camera('rtsp://printer/video', threading.Event(), Cv)
            self.assertEqual(os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'], 'previous')
        self.assertEqual(options, ['rtsp_transport;udp', 'rtsp_transport;tcp'])
        self.assertTrue(first.released)
        self.assertIs(capture, second)
        self.assertIs(frame, second.frame)
        self.assertEqual(transport, 'tcp')

    def test_cancelled_does_not_open(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaisesRegex(RuntimeError, 'stopped'):
            open_camera('rtsp://printer/video', stop, None)
