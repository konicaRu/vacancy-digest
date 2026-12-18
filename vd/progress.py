"""Ход выпуска для окна-монитора (решение 04.12).

main.py пишет out/monitor/status.json (этап, текущий источник, итоги источников), окно vd/monitor.py его читает.
Кнопки окна пишут out/monitor/control.json: {"run_id", "action": "postpone" | "skip", "at"}. main проверяет
его между источниками и перед письмом; если процесс не остановился сам (долгий источник), окно завершает его,
а следующий запуск по control.json записывает запуск как отложенный или пропущенный, а не как сбой.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

ACTIONS = ('postpone', 'skip')
SELECT, SEND = 'Отбор', 'Отправка письма'
DEFAULT_SECONDS = 10  # источник без истории — для процента, пока нет прошлых выпусков
REPLACE_TRIES, REPLACE_PAUSE = 10, 0.1  # Windows не даёт заменить файл, пока окно его читает (18.12) — ждём до ~1 с
log = logging.getLogger('digest')


class UserStop(Exception):
    """Пользователь нажал «Отложить на 1 час» или «Пропустить выпуск»."""

    def __init__(self, action: str):
        super().__init__(action)
        self.action = action


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    replace_file(tmp, path)


def replace_file(tmp: Path, path: Path) -> None:
    """os.replace с ожиданием: на Windows файл нельзя заменить, пока другой процесс его читает (18.12)."""
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_PAUSE)


def _write_quietly(path: Path, data: dict) -> None:
    """Файлы окна хода — только индикатор: не записались → предупреждение в лог, выпуск идёт дальше (18.12)."""
    try:
        write_json(path, data)
    except OSError as e:
        log.warning('окно хода: не удалось записать %s — %s', path.name, e)


def take_control(folder: Path) -> dict:
    """Команда окна, оставшаяся от прошлого запуска (окно завершило процесс): прочитать и убрать."""
    path = folder / 'control.json'
    control = read_json(path)
    path.unlink(missing_ok=True)
    return control if control.get('action') in ACTIONS else {}


def close_status(folder: Path, ok: bool, summary: str, next_step: str = '') -> None:
    """Итог для окна: выпуск закончен (успешно или нет); next_step — что будет дальше («Следующая попытка в …»)."""
    path = folder / 'status.json'
    data = read_json(path)
    if data:
        if not data.get('done'):
            data['finished'] = time.time()
        data.update(done=True, ok=ok, summary=summary, next=next_step, current=None, stage='done',
                    updated=time.time())
        _write_quietly(path, data)


class Progress:
    def __init__(self, folder: Path, run_id: int, issue: str, attempt: int, attempts: int):
        self.folder = folder
        (folder / 'control.json').unlink(missing_ok=True)
        self.durations = read_json(folder / 'durations.json')  # сколько шёл каждый этап в прошлых выпусках
        self.measured: dict[str, float] = {}
        self.data = {'run_id': run_id, 'pid': os.getpid(), 'issue': issue, 'attempt': attempt,
                     'attempts': attempts, 'started': time.time(), 'stage': 'collect', 'current': None,
                     'current_started': time.time(), 'plan': [], 'history': bool(self.durations),
                     'sources': [], 'done': False}
        self._save()

    def plan(self, labels: list[str]) -> None:
        """Все источники этого выпуска по порядку: процент и остаток — по их длительностям в прошлых выпусках."""
        known = [v for v in self.durations.values() if isinstance(v, (int, float))]
        default = sorted(known)[len(known) // 2] if known else DEFAULT_SECONDS
        self.data['plan'] = [[label, self.durations.get(label, default)] for label in [*labels, SELECT, SEND]]
        self._save()

    def _measure(self, label: str) -> float:
        seconds = round(time.time() - self.data['current_started'], 1)
        self.measured[label] = seconds
        self.data['current_started'] = time.time()
        return seconds

    def _save(self) -> None:
        self.data['updated'] = time.time()
        _write_quietly(self.folder / 'status.json', self.data)

    def check(self) -> None:
        control = read_json(self.folder / 'control.json')
        if control.get('run_id') == self.data['run_id'] and control.get('action') in ACTIONS:
            raise UserStop(control['action'])

    def stage(self, stage: str) -> None:
        self.check()
        if self.data['stage'] == 'select':
            self._measure(SELECT)
        self.data.update(stage=stage, current=None, current_started=time.time())
        self._save()

    def source(self, label: str) -> None:
        self.check()
        self.data.update(current=label, current_started=time.time())
        self._save()

    def source_done(self, label: str, new: int, error: str | None = None, warning: str | None = None) -> None:
        seconds = self._measure(label)
        self.data['sources'].append({'label': label, 'new': new, 'error': error, 'warning': warning,
                                     'seconds': seconds})
        self.data['current'] = None
        self._save()

    def finish(self, ok: bool, summary: str, next_step: str = '') -> None:
        self.data['next'] = next_step
        if self.data['stage'] == 'send':
            self._measure(SEND)
        self.data.update(done=True, ok=ok, summary=summary, current=None, stage='done', finished=time.time())
        self._save()
        # память длительностей: среднее прошлого и нынешнего — оценка подстраивается, но не скачет
        merged = dict(self.durations)
        for label, seconds in self.measured.items():
            old = merged.get(label)
            merged[label] = round((old + seconds) / 2, 1) if isinstance(old, (int, float)) else seconds
        _write_quietly(self.folder / 'durations.json', merged)


class NoProgress:
    """Вызовы collect_all из проверочных скриптов — без окна и файла хода."""

    def plan(self, labels: list[str]) -> None: ...
    def check(self) -> None: ...
    def stage(self, stage: str) -> None: ...
    def source(self, label: str) -> None: ...
    def source_done(self, label: str, new: int, error: str | None = None, warning: str | None = None) -> None: ...
    def finish(self, ok: bool, summary: str, next_step: str = '') -> None: ...
