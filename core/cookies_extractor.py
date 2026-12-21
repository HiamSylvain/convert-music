import json
import os
import shutil
import subprocess
import time
import winreg
from pathlib import Path

import websocket
import win32crypt

_APP_DIR = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'convert-music'
_APP_DIR.mkdir(parents=True, exist_ok=True)

PROFILE_DIR = str(_APP_DIR / 'chrome_profile')
COOKIES_DAT = str(_APP_DIR / 'cookies.dat')
COOKIES_TMP = str(_APP_DIR / 'cookies_tmp.txt')
YOUTUBE_URL = 'https://www.youtube.com'
LOGIN_URL = ('https://accounts.google.com/ServiceLogin?service=youtube&continue='
             'https%3A%2F%2Fwww.youtube.com%2Fsignin%3Faction_handle_signin%3Dtrue%26next%3D%252F')

# On pilote le vrai chrome.exe (signé par Google) via le protocole DevTools :
# aucun chromedriver patché, que Smart App Control bloquerait (WinError 4551).


def _find_chrome() -> str:
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r'Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe') as key:
                path, _ = winreg.QueryValueEx(key, '')
                if path and Path(path).is_file():
                    return path
        except OSError:
            pass
    for base in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
        root = os.environ.get(base)
        if root:
            path = Path(root) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'
            if path.is_file():
                return str(path)
    raise RuntimeError('Google Chrome est introuvable. Installez-le puis relancez.')


class _Chrome:
    """Instance de Chrome lancée sur le profil dédié, pilotée par CDP."""

    def __init__(self, url: str, headless: bool):
        port_file = Path(PROFILE_DIR) / 'DevToolsActivePort'
        port_file.unlink(missing_ok=True)

        args = [
            _find_chrome(),
            f'--user-data-dir={PROFILE_DIR}',
            '--profile-directory=Default',
            '--remote-debugging-port=0',
            '--no-first-run',
            '--no-default-browser-check',
        ]
        if headless:
            args.append('--headless=new')
        args.append(url)
        self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        deadline = time.time() + 20
        while True:
            try:
                port, browser_path = port_file.read_text().splitlines()[:2]
                break
            except (OSError, ValueError):
                if self._proc.poll() is not None or time.time() > deadline:
                    self._proc.kill()
                    raise RuntimeError('Chrome n\'a pas pu être démarré.')
                time.sleep(0.2)

        self._ws = websocket.create_connection(f'ws://127.0.0.1:{port}{browser_path}', timeout=15)
        self._next_id = 0

    def _call(self, method: str, **params) -> dict:
        self._next_id += 1
        msg_id = self._next_id
        self._ws.send(json.dumps({'id': msg_id, 'method': method, 'params': params}))
        while True:
            msg = json.loads(self._ws.recv())
            if msg.get('id') == msg_id:
                if 'error' in msg:
                    raise RuntimeError(f"CDP {method} : {msg['error'].get('message')}")
                return msg.get('result', {})

    def get_cookies(self) -> list[dict]:
        cookies = []
        for c in self._call('Storage.getCookies').get('cookies', []):
            domain = c.get('domain', '')
            if not (domain.endswith('youtube.com') or domain.endswith('google.com')):
                continue
            expires = c.get('expires', -1)
            cookies.append({
                'name': c['name'],
                'value': c['value'],
                'domain': domain,
                'path': c.get('path', '/'),
                'secure': c.get('secure', False),
                'httpOnly': c.get('httpOnly', False),
                'expiry': int(expires) if expires and expires > 0 else 0,
            })
        return cookies

    def quit(self):
        try:
            self._call('Browser.close')
        except Exception:
            pass
        try:
            self._ws.close()
        except Exception:
            pass
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._proc.kill()


def _is_logged_in(cookies: list[dict]) -> bool:
    # Un __Secure-3PSID seul peut survivre à une session expirée : exiger les
    # cookies de connexion réels (sinon yt-dlp reçoit des 401).
    names = {c['name'] for c in cookies if c['domain'].endswith('youtube.com')}
    return {'SID', 'SAPISID', 'LOGIN_INFO'} <= names


def _save_cookies(cookies: list):
    data = json.dumps(cookies).encode('utf-8')
    encrypted = win32crypt.CryptProtectData(data, None, None, None, None, 0)
    Path(COOKIES_DAT).write_bytes(encrypted)
    print(f'{len(cookies)} cookies chiffrés et sauvegardés.')


def get_cookiefile() -> str:
    encrypted = Path(COOKIES_DAT).read_bytes()
    _, data = win32crypt.CryptUnprotectData(encrypted, None, None, None, 0)
    cookies = json.loads(data.decode('utf-8'))

    with open(COOKIES_TMP, 'w', encoding='utf-8') as f:
        f.write('# Netscape HTTP Cookie File\n')
        for c in cookies:
            domain = c.get('domain', '')
            flag = 'TRUE' if domain.startswith('.') else 'FALSE'
            path = c.get('path', '/')
            secure = 'TRUE' if c.get('secure') else 'FALSE'
            expiry = int(c.get('expiry', 0))
            f.write(f"{domain}\t{flag}\t{path}\t{secure}\t{expiry}\t{c['name']}\t{c['value']}\n")

    return COOKIES_TMP


def reset_session():
    """Oublie la session YouTube : profil Chrome dédié et cookies sauvegardés."""
    for path in (COOKIES_DAT, COOKIES_TMP):
        Path(path).unlink(missing_ok=True)
    try:
        shutil.rmtree(PROFILE_DIR)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise RuntimeError(
            'Impossible de supprimer l\'ancien profil Chrome (encore ouvert ?). '
            'Fermez toutes les fenêtres Chrome de l\'application puis réessayez.'
        ) from e


def export_cookies(wait_fn=None, force=False):
    if wait_fn is None:
        wait_fn = lambda: print('Connectez-vous à YouTube dans la fenêtre Chrome, puis fermez-la.')

    if force:
        # Reconnexion manuelle : on repart d'un profil vierge, sinon une
        # session révoquée mais encore présente serait réutilisée.
        reset_session()
    else:
        # Toujours rafraîchir depuis le profil Chrome : YouTube fait tourner les
        # cookies de session, un cookies.dat ancien finit par être rejeté (401).
        try:
            cookies = _read_profile_cookies()
            if _is_logged_in(cookies):
                _save_cookies(cookies)
                return
        except Exception as e:
            print(f'Rafraîchissement silencieux des cookies impossible : {e}')

    _interactive_login(wait_fn)

    cookies = _read_profile_cookies()
    if not _is_logged_in(cookies):
        raise RuntimeError('Connexion YouTube non détectée. Relancez et connectez-vous dans la fenêtre Chrome.')
    _save_cookies(cookies)


def _read_profile_cookies() -> list[dict]:
    chrome = _Chrome(YOUTUBE_URL, headless=True)
    try:
        time.sleep(3)
        return chrome.get_cookies()
    finally:
        chrome.quit()


def _interactive_login(wait_fn):
    # Chrome ordinaire, SANS --remote-debugging-port : Google refuse la
    # connexion (« navigateur non sécurisé ») s'il détecte un Chrome piloté.
    proc = subprocess.Popen(
        [_find_chrome(), f'--user-data-dir={PROFILE_DIR}', '--profile-directory=Default',
         '--no-first-run', '--no-default-browser-check', LOGIN_URL],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    wait_fn()

    # On attend que l'utilisateur ferme lui-même la fenêtre : c'est la seule
    # fermeture qui garantit que Chrome a écrit la session sur le disque.
    proc.wait()
    time.sleep(1)


if __name__ == '__main__':
    export_cookies()
