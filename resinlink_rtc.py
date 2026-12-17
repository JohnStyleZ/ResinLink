"""Cloud camera (Agora RTC) for ResinLink.

Stock ELEGOO firmware publishes the printer camera to an Agora RTC channel named after the
printer serial. ResinLink joins that channel as a viewer (audience) with the slicer RTC identity
(rtcUserId 2258 and its rtcToken) from the ELEGOO cloud token response. The printer publishes by
itself, so no printer command is sent; Cmd 162 is never used and uid 2257 (the phone app) is never
used.

Like the RTM transport, the Agora RTC web SDK runs in a hidden browser page driven by Playwright
for Python (Microsoft Edge on Windows, which decodes H.264). Frames are pulled from the page as
JPEG images about 12 times per second.
"""
from __future__ import annotations

import base64
import hashlib
import os
import sys
import threading
import time
import uuid
from pathlib import Path

import resinlink_cloud as cloud
import resinlink_rtm as rtm

SDK_RELATIVE = Path('engines') / 'agora-rtc' / 'AgoraRTC_N-production.js'
SDK_SHA256 = '9b9c27e3bf86393d4e5db7e78fd1f96599a2dc40bfe46495b98771874e5edb54'
FAKE_ORIGIN = 'https://rtc.resinlink.local/'
FRAME_INTERVAL = 1 / 12
FIRST_FRAME_TIMEOUT = 30
FORBIDDEN_UIDS = {2257}

_BOOT = r'''
async ({appId, channel, token, uid}) => {
  const s = window.__rlrtc = {client: null, track: null, left: false, renew: false, error: '', mode: 'direct'};
  AgoraRTC.setLogLevel(4);
  const c = AgoraRTC.createClient({mode: 'live', codec: 'h264', role: 'audience'});
  s.client = c;
  window.rlCanvas = document.createElement('canvas');
  const v = document.createElement('div');
  v.id = 'rlvideo'; v.style.cssText = 'width:640px;height:360px;position:absolute;left:-10000px';
  document.body.appendChild(v);
  c.on('user-published', async (u, m) => {
    if (m !== 'video') return;
    try { await c.subscribe(u, 'video'); s.track = u.videoTrack; u.videoTrack.play('rlvideo'); s.publisher = u.uid; }
    catch (e) { s.error = 'subscribe failed: ' + (e && (e.message || e.code) || e); }
  });
  c.on('user-unpublished', (u, m) => { if (m === 'video' && s.track && u.uid === s.publisher) s.track = null; });
  c.on('user-left', (u) => { if (u.uid === s.publisher) { s.track = null; s.left = true; } });
  c.on('token-privilege-will-expire', () => { s.renew = true; });
  c.on('token-privilege-did-expire', () => { s.renew = true; s.error = 'token expired'; });
  const msg = e => String(e && (e.message || e.code) || e);
  try {
    await c.join(appId, channel, token, uid);
  } catch (e) {
    s.directError = msg(e);
    try { await c.leave(); } catch (x) {}
    try {
      c.startProxyServer(5);
      s.mode = 'proxy';
      await c.join(appId, channel, token, uid);
    } catch (e2) {
      return 'join failed: direct: ' + s.directError + '; proxy: ' + msg(e2);
    }
  }
  window.rlGrab = () => {
    const t = s.track;
    if (!t) return null;
    let img;
    try { img = t.getCurrentFrameData(); } catch (e) { return null; }
    if (!img || !img.width) return null;
    const cv = window.rlCanvas;
    cv.width = img.width; cv.height = img.height;
    cv.getContext('2d').putImageData(img, 0, 0);
    return cv.toDataURL('image/jpeg', 0.8);
  };
  return 'ok';
}
'''

_STATE = r'''() => { const s = window.__rlrtc || {}; return {left: !!s.left, renew: !!s.renew, error: s.error || '',
  mode: s.mode || '', subscribed: !!s.track, remote: (s.client && s.client.remoteUsers || []).map(u => u.uid)}; }'''
_CLEAR_RENEW = r'''() => { if (window.__rlrtc) window.__rlrtc.renew = false; }'''
_RENEW = r'''async (token) => { await window.__rlrtc.client.renewToken(token); return 'ok'; }'''
_LEAVE = r'''async () => { const s = window.__rlrtc; if (!s || !s.client) return 'ok';
  try { await s.client.leave(); } catch (e) {}
  try { s.client.stopProxyServer(); } catch (e) {}
  return 'ok'; }'''


def find_sdk():
    candidates = []
    if os.environ.get('RESINLINK_AGORA_RTC'):
        candidates.append(Path(os.environ['RESINLINK_AGORA_RTC']))
    candidates += [rtm.app_dir() / SDK_RELATIVE, Path(sys.executable).resolve().parent / SDK_RELATIVE]
    for path in candidates:
        if path.is_file():
            return path
    return None


def runtime_problem():
    problem = rtm.runtime_problem()
    if problem:
        return problem
    if find_sdk() is None:
        return 'The cloud camera needs the Agora RTC web SDK. Run: python tools/setup_agora_rtc.py'
    return None


class RtcViewer:
    """One audience session in a hidden browser page. Use from a single thread."""

    def __init__(self, credentials, sdk_path=None, headless=True):
        from playwright.sync_api import sync_playwright
        if int(credentials.uid) in FORBIDDEN_UIDS:
            raise cloud.CloudError('Refusing to join the cloud camera with the phone-app identity.')
        sdk_path = Path(sdk_path) if sdk_path else find_sdk()
        if sdk_path is None:
            raise cloud.CloudError(runtime_problem() or 'Agora RTC SDK not found.')
        data = sdk_path.read_bytes()
        if hashlib.sha256(data).hexdigest() != SDK_SHA256:
            raise cloud.CloudError('The Agora RTC web SDK file failed its checksum. Run: python tools/setup_agora_rtc.py')
        self.mode = ''
        self.browser = None
        from resinlink_browser import configure_bundled_browser
        configure_bundled_browser()
        self._manager = sync_playwright().start()
        try:
            errors = []
            for channel in rtm.browser_channels():
                try:
                    self.browser = self._manager.chromium.launch(channel=channel, headless=headless) if channel else \
                        self._manager.chromium.launch(headless=headless)
                    break
                except Exception as error:
                    errors.append(f'{channel or "chromium"}: {str(error).splitlines()[0]}')
            if self.browser is None:
                raise cloud.CloudError('No usable browser for the cloud camera (' + '; '.join(errors) +
                                       '). Install Google Chrome, or run: python -m playwright install chromium')
            self.page = self.browser.new_page()
            self.page.route(FAKE_ORIGIN + '**', lambda route: route.fulfill(
                content_type='text/html', body='<!doctype html><html><body></body></html>'))
            self.page.goto(FAKE_ORIGIN, timeout=15000)
            self.page.add_script_tag(content=data.decode('utf-8'))
            result = self.page.evaluate(_BOOT, {'appId': credentials.app_id, 'channel': credentials.channel,
                                                'token': credentials.token, 'uid': int(credentials.uid)})
            if result != 'ok':
                raise cloud.CloudError('Cloud camera ' + str(result))
            self.mode = self.state().get('mode', '')
        except Exception:
            self.close()
            raise

    def grab(self):
        """JPEG bytes of the newest decoded frame, or None."""
        data = self.page.evaluate('() => window.rlGrab ? window.rlGrab() : null')
        if not data:
            return None
        return base64.b64decode(data.split(',', 1)[1])

    def state(self):
        return self.page.evaluate(_STATE)

    def renew(self, token):
        self.page.evaluate(_CLEAR_RENEW)
        self.page.evaluate(_RENEW, token)

    def close(self):
        page = getattr(self, 'page', None)
        if page is not None and self.browser is not None:
            try:
                page.evaluate(_LEAVE)
            except Exception:
                pass
        for closer in (self.browser, getattr(self, '_manager', None)):
            if closer is None:
                continue
            try:
                closer.close() if closer is self.browser else closer.stop()
            except Exception:
                pass
        self.browser = None
        self._manager = None


class CloudCamera:
    """Same interface as resinlink.Camera (token, stop, events.camera / events.camera_state), fed by RTC."""

    def __init__(self, credentials_source, events, viewer_factory=RtcViewer, clock=time.monotonic):
        self.credentials_source = credentials_source
        self.events = events
        self.viewer_factory = viewer_factory
        self.clock = clock
        self.token = uuid.uuid4().hex
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True, name='cloud-camera')
        self.thread.start()

    def loop(self):
        from PySide6.QtGui import QImage
        viewer = None
        try:
            self.events.camera_state.emit(self.token, 'Connecting to cloud camera…')
            credentials = self.credentials_source()
            viewer = self.viewer_factory(credentials)
            started = self.clock()
            got_frame = False
            last_state = 0
            while not self.stop.is_set():
                jpeg = viewer.grab()
                if jpeg:
                    image = QImage.fromData(jpeg, 'JPG')
                    if not image.isNull():
                        got_frame = True
                        self.events.camera.emit(self.token, image)
                        self.events.camera_state.emit(self.token, f'Live (cloud) · {image.width()} × {image.height()}')
                now = self.clock()
                if not got_frame and now - started > FIRST_FRAME_TIMEOUT:
                    raise RuntimeError('No video from the printer over the cloud. Is the printer online?')
                if now - last_state > 2:
                    last_state = now
                    state = viewer.state()
                    if state.get('renew'):
                        viewer.renew(self.credentials_source().token)
                    if state.get('left') and got_frame:
                        raise RuntimeError('The printer stopped sending video (offline?).')
                    if state.get('error') and not got_frame and now - started > 10:
                        raise RuntimeError(state['error'])
                self.stop.wait(FRAME_INTERVAL)
        except Exception as exc:
            if not self.stop.is_set():
                self.events.camera_state.emit(self.token, 'Camera unavailable: ' + str(exc))
        finally:
            if viewer is not None:
                viewer.close()
            if self.stop.is_set():
                self.events.camera_state.emit(self.token, 'Camera stopped')
