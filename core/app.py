import os
import sys
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cookies_extractor import export_cookies
from downloader import download_playlist
from youtube_auth import get_user_playlists


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('Convert Music')
        self.geometry('500x450')
        self.resizable(False, False)

        self._playlists = []
        self._output_dir = os.path.expanduser('~/Downloads')

        self._build_ui()
        self._load_playlists()

    def _build_ui(self):
        header = tk.Frame(self)
        header.pack(fill='x', padx=20, pady=10)
        tk.Label(header, text='Mes Playlists YouTube', font=('Arial', 14, 'bold')).pack(side='left')
        self._reconnect_btn = tk.Button(header, text='Se reconnecter', command=self._on_reconnect)
        self._reconnect_btn.pack(side='right')
        self._refresh_btn = tk.Button(header, text='Rafraîchir', command=self._on_refresh)
        self._refresh_btn.pack(side='right', padx=5)

        frame = tk.Frame(self)
        frame.pack(fill='both', expand=True, padx=20)

        scrollbar = tk.Scrollbar(frame)
        scrollbar.pack(side='right', fill='y')

        self._listbox = tk.Listbox(frame, yscrollcommand=scrollbar.set, font=('Arial', 11))
        self._listbox.pack(fill='both', expand=True)
        scrollbar.config(command=self._listbox.yview)

        folder_frame = tk.Frame(self)
        folder_frame.pack(fill='x', padx=20, pady=8)
        tk.Label(folder_frame, text='Dossier :').pack(side='left')
        self._folder_label = tk.Label(folder_frame, text=self._output_dir, fg='gray')
        self._folder_label.pack(side='left', padx=5)
        tk.Button(folder_frame, text='Choisir', command=self._choose_folder).pack(side='right')

        self._download_btn = tk.Button(
            self, text='Télécharger en MP3', command=self._on_download,
            bg='#FF0000', fg='white', font=('Arial', 12, 'bold'), pady=8,
        )
        self._download_btn.pack(fill='x', padx=20, pady=4)

        self._progress = ttk.Progressbar(self, mode='determinate')
        self._progress.pack(fill='x', padx=20, pady=2)

        self._status = tk.Label(self, text='', fg='gray')
        self._status.pack(pady=4)

    def _set_load_buttons(self, state):
        self._reconnect_btn.config(state=state)
        self._refresh_btn.config(state=state)

    def _load_playlists(self, force_login=False, status_text=None):
        self._set_load_buttons('disabled')
        self._download_btn.config(state='disabled')
        if status_text is None:
            status_text = 'Connexion à YouTube...' if force_login else 'Chargement des playlists...'
        self._status.config(text=status_text)
        threading.Thread(target=self._fetch_playlists, args=(force_login,), daemon=True).start()

    def _on_refresh(self):
        self._listbox.delete(0, 'end')
        self._playlists = []
        self._load_playlists(status_text='Rafraîchissement des playlists...')

    def _on_reconnect(self):
        if not messagebox.askyesno(
            'Se reconnecter',
            'La session YouTube actuelle va être oubliée et une fenêtre Chrome '
            's\'ouvrira pour vous reconnecter.\n\nContinuer ?'
        ):
            return
        self._listbox.delete(0, 'end')
        self._playlists = []
        self._load_playlists(force_login=True)

    def _fetch_playlists(self, force_login=False):
        try:
            def _wait():
                # Message informatif seulement : export_cookies attend lui-même
                # la fermeture de la fenêtre Chrome.
                self.after(0, lambda: messagebox.showinfo(
                    'Connexion requise',
                    'Connectez-vous à YouTube dans la fenêtre Chrome qui vient de s\'ouvrir.\n\n'
                    'Quand votre photo de profil apparaît sur YouTube, FERMEZ la fenêtre Chrome : '
                    'le chargement des playlists démarrera tout seul.'
                ))
            export_cookies(wait_fn=_wait, force=force_login)
            self.after(0, lambda: self._status.config(text='Chargement des playlists...'))
            self._playlists = get_user_playlists()
            self.after(0, self._populate_listbox)

        except Exception as e:
            traceback.print_exc()
            err = str(e)
            self.after(0, lambda: self._status.config(text=f'Erreur : {err}'))
        finally:
            self.after(0, lambda: self._set_load_buttons('normal'))
            self.after(0, lambda: self._download_btn.config(state='normal'))

    def _populate_listbox(self):
        self._listbox.delete(0, 'end')
        for p in self._playlists:
            tag = '[Privée] ' if p.get('private') else ''
            self._listbox.insert('end', f"{tag}{p['title']} ({p.get('count', '?')} vidéos)")
        self._status.config(text=f'{len(self._playlists)} playlist(s) trouvée(s).')

    def _choose_folder(self):
        folder = filedialog.askdirectory(initialdir=self._output_dir)
        if folder:
            self._output_dir = folder
            self._folder_label.config(text=folder)

    def _on_download(self):
        selection = self._listbox.curselection()
        if not selection:
            messagebox.showwarning('Attention', 'Sélectionnez une playlist.')
            return

        playlist = self._playlists[selection[0]]
        total = playlist.get('count', 0)

        self._download_btn.config(state='disabled')
        self._set_load_buttons('disabled')
        self._progress.config(maximum=total, value=0)
        self._status.config(text=f'0 / {total} vidéos')

        def on_progress(done):
            self.after(0, lambda: self._progress.config(value=done))
            self.after(0, lambda: self._status.config(text=f'{done} / {total} vidéos'))

        def _run_download():
            try:
                download_playlist(playlist['url'], self._output_dir, on_progress=on_progress)
                self.after(0, lambda: self._progress.config(value=total))
                self.after(0, lambda: self._status.config(text='Terminé !'))
            except Exception as e:
                err = str(e)
                self.after(0, lambda: self._status.config(text=f'Erreur : {err}'))
            finally:
                self.after(0, lambda: self._download_btn.config(state='normal'))
                self.after(0, lambda: self._set_load_buttons('normal'))

        threading.Thread(target=_run_download, daemon=True).start()


if __name__ == '__main__':
    App().mainloop()
