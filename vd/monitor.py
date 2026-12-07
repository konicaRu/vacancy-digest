"""Окно хода выпуска (решение 04.12): маленькое окно в правом нижнем углу, поверх остальных, без перехвата фокуса.

Запуск: main.py открывает его сам (`pythonw -m vd.monitor out/monitor`). Окно только читает status.json и пишет
control.json (vd/progress.py). Крестик и «Свернуть» сворачивают окно — сбор идёт дальше.
«Отложить на 1 час» / «Пропустить выпуск»: main останавливается между источниками; если за 15 секунд не
остановился (долгий источник) — окно завершает процесс. Отправку письма (этап send) окно не прерывает.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

from vd.progress import SELECT, SEND, read_json, write_json

STAGES = {'collect': 'Сбор', 'select': 'Отбор', 'send': 'Отправка письма', 'done': 'Готово'}
STOP_WAIT = 15        # секунд ждём, пока main остановится сам
CLOSE_AFTER_OK = 60   # гладкий выпуск — окно закрывается само через минуту
WIDTH, HEIGHT = 440, 380


def _elapsed(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f'{seconds // 60} мин {seconds % 60:02d} с'


NEXT_OK = 'Выпуск закончен. Окно закроется само через {} с'
NEXT_FAIL = 'Выпуск закончен, сейчас ничего не выполняется. Окно оставлено, чтобы вы увидели ошибки, — закройте его'
NEXT_CUT = 'Сейчас ничего не выполняется. Следующая попытка — по расписанию через 20 минут'


def describe(status: dict, now: float, alive: bool, close_in: int = CLOSE_AFTER_OK) -> dict:
    """Текст окна по status.json: заголовок, строка этапа, строки источников, итог, «что дальше» и состояние."""
    title = f'Дайджест вакансий · {status.get("issue", "")}'
    if status.get('attempts'):
        title += f' · попытка {status.get("attempt", 1)} из {status["attempts"]}'
    lines = []
    for row in status.get('sources', []):
        line = f'{row["label"]} — новых {row["new"]}'
        if row.get('error'):
            line = f'{row["label"]} — ошибка: {row["error"]}'[:150]
        elif row.get('warning'):
            line += ' (прочитан не целиком)'
        lines.append(line)
    percent, left = _percent(status, now)
    progress = f'{percent}%'
    if status.get('history') and not status.get('done'):
        progress += ' · осталось ' + ('меньше минуты' if left < 60 else f'~{-(-int(left) // 60)} мин')
    stage = STAGES.get(status.get('stage'), status.get('stage', ''))
    if status.get('current'):
        stage += f': {status["current"]}'
    # выпуск окончен — часы стоят на итоге; процесс исчез без итога — на последнем обновлении
    end = status.get('finished', now) if status.get('done') else now if alive else status.get('updated', now)
    stage += f' · {_elapsed(end - status.get("started", end))}'
    if status.get('done'):
        state = 'done-ok' if status.get('ok') else 'done-fail'
        return {'title': title, 'stage': stage, 'lines': lines, 'summary': status.get('summary', ''),
                'next': status.get('next') or (NEXT_OK.format(close_in) if state == 'done-ok' else NEXT_FAIL),
                'state': state, 'percent': 100, 'progress': '100%'}
    if not alive:
        return {'title': title, 'stage': stage, 'lines': lines, 'state': 'cut-off', 'percent': percent,
                'progress': progress, 'next': NEXT_CUT,
                'summary': 'Запуск прерван (процесс завершился без итога) — повтор по расписанию через 20 минут'}
    return {'title': title, 'stage': stage, 'lines': lines, 'summary': '', 'state': 'running',
            'percent': percent, 'progress': progress, 'next': ''}


def _percent(status: dict, now: float) -> tuple[int, float]:
    """Готовность по длительностям этапов из прошлых выпусков: (процент, секунд осталось)."""
    weights = {label: float(seconds) for label, seconds in status.get('plan', [])}
    total = sum(weights.values())
    if not total:
        return 0, 0.0
    done = [row['label'] for row in status.get('sources', [])]
    stage = status.get('stage')
    if stage in ('send', 'done'):
        done.append(SELECT)
    current = status.get('current') or {'select': SELECT, 'send': SEND}.get(stage)
    passed = sum(weights.get(label, 0) for label in done)
    if current:
        passed += min(now - status.get('current_started', now), weights.get(current, 0) * 0.95)
    return min(99, int(100 * passed / total)), max(0.0, total - passed)


def may_kill(status: dict) -> bool:
    """Письмо уже отправляется — прерывать нельзя: оно могло уйти, а база не успеет это записать."""
    return status.get('stage') != 'send' and not status.get('done')


def _alive(pid: int) -> bool:
    if not pid:
        return False
    if sys.platform != 'win32':
        import os
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    import ctypes
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    try:
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


def _kill(pid: int) -> None:
    if sys.platform == 'win32':
        import ctypes
        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if handle:
            kernel.TerminateProcess(handle, 1)
            kernel.CloseHandle(handle)
    else:
        import os
        import signal
        os.kill(pid, signal.SIGTERM)


def _no_activate(root) -> None:
    """Окно не забирает фокус ни при появлении, ни при нажатии кнопок (WS_EX_NOACTIVATE)."""
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        user = ctypes.windll.user32
        hwnd = user.GetParent(root.winfo_id()) or root.winfo_id()
        style = user.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
        user.SetWindowLongW(hwnd, -20, style | 0x08000000)  # WS_EX_NOACTIVATE
    except Exception:
        pass


class Monitor:
    def __init__(self, folder: Path):
        import tkinter as tk

        self.tk = tk
        self.folder = folder
        self.status = read_json(folder / 'status.json')
        self.run_id = self.status.get('run_id')
        self.stop_sent: float | None = None
        self.close_at: float | None = None

        self.root = root = tk.Tk()
        root.title('Дайджест вакансий')
        root.attributes('-topmost', True)
        x = root.winfo_screenwidth() - WIDTH - 16
        y = root.winfo_screenheight() - HEIGHT - 72  # над панелью задач
        root.geometry(f'{WIDTH}x{HEIGHT}+{x}+{y}')
        root.protocol('WM_DELETE_WINDOW', root.iconify)  # крестик не прерывает сбор

        self.title = tk.Label(root, anchor='w', font=('Segoe UI', 10, 'bold'))
        self.title.pack(fill='x', padx=10, pady=(8, 0))
        self.stage = tk.Label(root, anchor='w', font=('Segoe UI', 9))
        self.stage.pack(fill='x', padx=10)
        from tkinter import ttk
        line = tk.Frame(root)
        line.pack(fill='x', padx=10, pady=(4, 0))
        self.bar = ttk.Progressbar(line, maximum=100)
        self.bar.pack(side='left', fill='x', expand=True)
        self.percent = tk.Label(line, anchor='e', width=24, font=('Segoe UI', 9))
        self.percent.pack(side='right')
        self.box = tk.Listbox(root, font=('Segoe UI', 9), activestyle='none', highlightthickness=0)
        self.box.pack(fill='both', expand=True, padx=10, pady=6)
        self.summary = tk.Label(root, anchor='w', justify='left', wraplength=WIDTH - 20, font=('Segoe UI', 9, 'bold'))
        self.summary.pack(fill='x', padx=10)
        self.next = tk.Label(root, anchor='w', justify='left', wraplength=WIDTH - 20, font=('Segoe UI', 9))
        self.next.pack(fill='x', padx=10, pady=(2, 0))
        bar = tk.Frame(root)
        bar.pack(fill='x', padx=10, pady=8)
        self.postpone = tk.Button(bar, text='Отложить на 1 час', command=lambda: self.stop('postpone'))
        self.skip = tk.Button(bar, text='Пропустить выпуск', command=lambda: self.stop('skip'))
        self.hide = tk.Button(bar, text='Свернуть', command=root.iconify)
        for button in (self.postpone, self.skip):
            button.pack(side='left', padx=(0, 6))
        self.hide.pack(side='right')

        root.update_idletasks()
        _no_activate(root)
        self.tick()

    def stop(self, action: str) -> None:
        if self.stop_sent or not self.run_id:
            return
        write_json(self.folder / 'control.json',
                   {'run_id': self.run_id, 'action': action, 'at': datetime.now().isoformat(timespec='seconds')})
        self.stop_sent = time.time()
        for button in (self.postpone, self.skip):
            button.config(state='disabled')
        self.summary.config(text='Останавливаю…')

    def tick(self) -> None:
        status = read_json(self.folder / 'status.json')
        if status.get('run_id') == self.run_id:
            self.status = status
        now = time.time()
        alive = _alive(self.status.get('pid', 0))
        if self.stop_sent and alive and may_kill(self.status) and now - self.stop_sent > STOP_WAIT:
            _kill(self.status['pid'])  # следующий запуск запишет остановку по control.json, не как сбой
            alive = False
            postponed = read_json(self.folder / 'control.json').get('action') == 'postpone'
            self.status = dict(self.status, done=True, ok=True, finished=now,
                               summary='Остановлено: выпуск отложен на 1 час' if postponed
                               else 'Остановлено: выпуск пропущен',
                               next=f'Следующая попытка в {datetime.fromtimestamp(now + 3600):%H:%M}' if postponed
                               else 'Всё новое придёт следующим выпуском')
        if self.status.get('done') and self.status.get('ok'):
            self.close_at = self.close_at or now + CLOSE_AFTER_OK
        view = describe(self.status, now, alive, max(0, int((self.close_at or now) - now)))
        self.title.config(text=view['title'])
        self.stage.config(text=view['stage'])
        self.bar['value'] = view['percent']
        self.percent.config(text=view['progress'])
        if self.box.size() != len(view['lines']):
            self.box.delete(0, 'end')
            for line in view['lines']:
                self.box.insert('end', line)
                if 'ошибка' in line:
                    self.box.itemconfig('end', fg='#b00020')
            self.box.see('end')
        if view['state'] != 'running':
            self.summary.config(text=view['summary'], fg='#1b5e20' if view['state'] == 'done-ok' else '#b00020')
            self.next.config(text='Что дальше: ' + view['next'])
            for button in (self.postpone, self.skip):
                button.pack_forget()
            if view['state'] == 'done-ok':
                self.hide.config(text=f'Закрыть ({int(self.close_at - now)})', command=self.root.destroy)
                if now >= self.close_at:
                    self.root.destroy()
                    return
            else:  # ошибки — итог остаётся, пока не закроют
                self.hide.config(text='Закрыть', command=self.root.destroy)
                self.root.protocol('WM_DELETE_WINDOW', self.root.destroy)
        elif self.stop_sent:
            self.summary.config(text='Останавливаю… (если источник долгий — до 15 секунд)')
        self.root.after(500, self.tick)

    def run(self) -> None:
        self.root.mainloop()


def main(argv: list[str]) -> int:
    folder = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[1] / 'out' / 'monitor'
    Monitor(folder).run()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
