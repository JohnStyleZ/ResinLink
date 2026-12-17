"""Agora RTM transport for ResinLink cloud control.

ELEGOO's printers talk to the cloud through Agora RTM. Agora ships no Windows RTM SDK
for Python, so ResinLink loads Agora's official Web SDK (agora-rtm-sdk 2.2.4) in a
headless browser page driven by Playwright for Python. On Windows the already-installed
Microsoft Edge is used, so no Node.js and no separate browser download are required.

The SDK file is obtained with "python tools/setup_agora_rtm.py" (pinned SHA-256) and
kept in engines/agora-rtm/, which Git ignores.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import resinlink_cloud as cloud

SDK_RELATIVE = Path('engines') / 'agora-rtm' / 'agora-rtm.js'
SDK_SHA256 = 'ab88be7d970ad01b9fcc38ef533f5371ae5b828530f0d6c4925edec67542ab57'
FAKE_ORIGIN = 'https://rtm.resinlink.local/'
LOGIN_TIMEOUT_MS = 20000
KICK_REASONS = ('SAME_UID_LOGIN', 'KICKED_OUT_BY_SERVER')

_BOOT = r'''
async ({appId, uid, token, channel, device}) => {
  const state = window.__rl = {inbox: [], status: 'CONNECTING', rtm: null, device};
  const {RTM} = window.AgoraRTM;
  // cloudProxy tunnels over TCP 443; Agora's direct edge ports are often blocked.
  const rtm = new RTM(appId, uid, {logLevel: 'error', logUpload: false, cloudProxy: true});
  state.rtm = rtm;
  rtm.addEventListener('message', e => {
    let msg = e.message;
    if (typeof msg !== 'string') { try { msg = new TextDecoder().decode(msg); } catch (x) { msg = String(msg); } }
    state.inbox.push({publisher: e.publisher, message: msg});
    if (state.inbox.length > 500) state.inbox.splice(0, state.inbox.length - 500);
  });
  rtm.addEventListener('status', e => { state.status = e.state; state.reason = e.reason || ''; });
  const result = await Promise.race([
    rtm.login({token}).then(() => 'ok', e => 'login error ' + (e && (e.code || '')) + ' ' + (e && (e.reason || e.message) || e)),
    new Promise(r => setTimeout(() => r('login timeout'), ''' + str(LOGIN_TIMEOUT_MS) + r''')),
  ]);
  if (result !== 'ok') { rtm.logout().catch(() => {}); return result; }
  state.status = 'CONNECTED';
  try { await rtm.subscribe(channel, {withMessage: true}); } catch (e) { /* replies arrive as USER messages */ }
  return 'ok';
}
'''

_PUBLISH = r'''
async (text) => {
  const s = window.__rl;
  await s.rtm.publish(s.device, text, {channelType: 'USER', customType: 'PlainText'});
  return 'ok';
}
'''

_POLL = r'''() => { const s = window.__rl; return {status: s.status, reason: s.reason || '', items: s.inbox.splice(0)}; }'''


def app_dir():
    if getattr(sys, 'frozen', False):
        return Path(getattr(sys, '_MEIPASS', Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def find_sdk():
    candidates = []
    if os.environ.get('RESINLINK_AGORA_RTM'):
        candidates.append(Path(os.environ['RESINLINK_AGORA_RTM']))
    candidates += [app_dir() / SDK_RELATIVE, Path(sys.executable).resolve().parent / SDK_RELATIVE]
    for path in candidates:
        if path.is_file():
            return path
    return None


def runtime_problem():
    """None when cloud control can run, otherwise a readable setup instruction."""
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return 'Cloud control needs Playwright for Python. Run: python -m pip install -r requirements.txt'
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return 'Cloud control needs the cryptography package. Run: python -m pip install -r requirements.txt'
    if find_sdk() is None:
        return 'Cloud control needs the Agora RTM web SDK. Run: python tools/setup_agora_rtm.py'
    return None


def browser_channels():
    preferred = os.environ.get('RESINLINK_BROWSER', '').strip()
    if preferred:
        return [None if preferred.lower() == 'chromium' else preferred]
    if sys.platform == 'win32':
        return ['msedge', 'chrome', None]
    return ['chrome', None, 'msedge']


class PlaywrightTransport:
    """One logged-in RTM session in a headless browser page. Use from a single thread."""

    def __init__(self, credentials: cloud.RtmCredentials, device_uid: str, sdk_path=None, headless=True):
        from playwright.sync_api import sync_playwright
        sdk_path = Path(sdk_path) if sdk_path else find_sdk()
        if sdk_path is None:
            raise cloud.CloudError(runtime_problem() or 'Agora RTM SDK not found.')
        sdk = sdk_path.read_text(encoding='utf-8')
        self._open = False
        self.kicked = False
        from resinlink_browser import configure_bundled_browser
        configure_bundled_browser()
        self._manager = sync_playwright().start()
        self.browser = None
        try:
            errors = []
            for channel in browser_channels():
                try:
                    self.browser = self._manager.chromium.launch(channel=channel, headless=headless) if channel else \
                        self._manager.chromium.launch(headless=headless)
                    break
                except Exception as error:
                    errors.append(f'{channel or "chromium"}: {str(error).splitlines()[0]}')
            if self.browser is None:
                raise cloud.CloudError('No usable browser for cloud messaging (' + '; '.join(errors) +
                                       '). Install Chrome or Edge, or run: python -m playwright install chromium')
            self.page = self.browser.new_page()
            self.page.route(FAKE_ORIGIN + '**', lambda route: route.fulfill(
                content_type='text/html', body='<!doctype html><html><body></body></html>'))
            self.page.goto(FAKE_ORIGIN, timeout=15000)
            self.page.add_script_tag(content=sdk)
            result = self.page.evaluate(_BOOT, {'appId': credentials.app_id, 'uid': credentials.uid,
                                                'token': credentials.token, 'channel': credentials.channel(),
                                                'device': device_uid})
            if result != 'ok':
                raise cloud.CloudError('Agora RTM ' + str(result))
            self._open = True
        except Exception:
            self.close()
            raise

    def publish(self, text):
        self.page.evaluate(_PUBLISH, text)

    def poll(self):
        state = self.page.evaluate(_POLL)
        if state.get('status') in ('DISCONNECTED', 'FAILED'):
            self._open = False
            # Another client logged in with the same RTM user (e.g. ElegooSlicer or a second ResinLink).
            self.kicked = state.get('reason') in KICK_REASONS
        return state.get('items') or []

    def is_open(self):
        return self._open

    def close(self):
        self._open = False
        for closer in (getattr(self, 'browser', None), getattr(self, '_manager', None)):
            if closer is None:
                continue
            try:
                closer.close() if closer is self.browser else closer.stop()
            except Exception:
                pass
        self.browser = None
        self._manager = None


def open_link(matrix: cloud.MatrixClient, printer: cloud.CloudPrinter, on_message=None, on_state=None, keep_open=True):
    """CloudLink to one printer using the browser transport. With keep_open the session is opened in the
    background right away and re-opened automatically (new RTM token, dropped connection)."""
    return cloud.CloudLink(lambda creds: PlaywrightTransport(creds, printer.device_uid),
                           matrix.rtm_credentials, printer.device_uid, on_message, on_state, keep_open=keep_open)
