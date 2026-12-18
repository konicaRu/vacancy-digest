"""Окно-монитор выпуска (решение 04.12): файл хода выпуска, кнопки и текст окна."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vd import monitor, progress


class ProgressFileTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_button_of_another_run_is_ignored(self):
        p = progress.Progress(self.folder, run_id=7, issue='вечер', attempt=1, attempts=3)
        progress.write_json(self.folder / 'control.json', {'run_id': 6, 'action': 'skip'})
        p.source('TG · wntdan')  # не своя команда — сбор идёт дальше
        progress.write_json(self.folder / 'control.json', {'run_id': 7, 'action': 'postpone'})
        with self.assertRaises(progress.UserStop) as stop:
            p.source('Хабр Карьера')
        self.assertEqual(stop.exception.action, 'postpone')

    def test_new_run_clears_old_button_and_leftover_command_is_taken_once(self):
        progress.write_json(self.folder / 'control.json', {'run_id': 3, 'action': 'skip'})
        self.assertEqual(progress.take_control(self.folder)['run_id'], 3)
        self.assertEqual(progress.take_control(self.folder), {})
        progress.write_json(self.folder / 'control.json', {'run_id': 3, 'action': 'skip'})
        progress.Progress(self.folder, run_id=4, issue='утро', attempt=1, attempts=3)
        self.assertFalse((self.folder / 'control.json').exists())

    def test_file_held_by_window_is_replaced_after_a_short_wait(self):
        # 18.12: окно читало status.json в момент замены → WinError 5 и упал весь выпуск после 25 мин сбора
        real, calls = os.replace, []

        def busy_twice(src, dst):
            calls.append(dst)
            if len(calls) <= 2:
                raise PermissionError(5, 'Отказано в доступе')
            real(src, dst)
        with mock.patch.object(progress.os, 'replace', busy_twice), mock.patch.object(progress.time, 'sleep'):
            progress.write_json(self.folder / 'status.json', {'stage': 'select'})
        self.assertEqual(len(calls), 3)
        self.assertEqual(progress.read_json(self.folder / 'status.json'), {'stage': 'select'})

    def test_status_that_cannot_be_written_does_not_stop_the_issue(self):
        p = progress.Progress(self.folder, run_id=8, issue='утро', attempt=1, attempts=3)
        busy = mock.Mock(side_effect=PermissionError(5, 'Отказано в доступе'))
        with mock.patch.object(progress.os, 'replace', busy), mock.patch.object(progress.time, 'sleep'), \
                self.assertLogs('digest', 'WARNING') as log:
            p.stage('select')                      # окно хода — только индикатор: выпуск идёт дальше
            p.finish(True, 'готово')
        self.assertIn('окно хода', log.output[0])
        progress.write_json(self.folder / 'control.json', {'run_id': 8, 'action': 'skip'})
        with self.assertRaises(progress.UserStop):  # кнопки окна по-прежнему работают
            p.check()


class DescribeTests(unittest.TestCase):
    STATUS = {'run_id': 1, 'pid': 10, 'issue': 'вечер', 'attempt': 2, 'attempts': 3, 'started': 1000.0,
              'stage': 'collect', 'current': 'Хабр Карьера', 'done': False,
              'sources': [{'label': 'TG · wntdan', 'new': 7, 'error': None, 'warning': None},
                          {'label': 'Сбер', 'new': 0, 'error': 'ConnectTimeout', 'warning': None}]}

    def test_running_shows_issue_attempt_stage_current_source_and_counts(self):
        view = monitor.describe(self.STATUS, now=1185.0, alive=True)
        self.assertEqual(view['state'], 'running')
        self.assertIn('вечер', view['title'])
        self.assertIn('попытка 2 из 3', view['title'])
        self.assertIn('Сбор', view['stage'])
        self.assertIn('Хабр Карьера', view['stage'])
        self.assertIn('3 мин 05 с', view['stage'])
        self.assertIn('TG · wntdan — новых 7', view['lines'])
        self.assertTrue(any('Сбер' in line and 'ConnectTimeout' in line for line in view['lines']))

    def test_finished_and_cut_off_states(self):
        ok = dict(self.STATUS, done=True, ok=True, summary='Письмо отправлено: 7 вакансий')
        self.assertEqual(monitor.describe(ok, now=1200.0, alive=False)['state'], 'done-ok')
        bad = dict(ok, ok=False, summary='Письмо не ушло')
        self.assertEqual(monitor.describe(bad, now=1200.0, alive=False)['state'], 'done-fail')
        cut = monitor.describe(dict(self.STATUS, updated=1030.0), now=1200.0, alive=False)
        self.assertIn('0 мин 30 с', cut['stage'])
        self.assertEqual(cut['state'], 'cut-off')
        self.assertIn('прерван', cut['summary'])

    def test_clock_stops_when_issue_is_finished(self):
        # 04.12: после итога время в окне продолжало идти («Готово · 2 мин 03 с» и дальше)
        done = dict(self.STATUS, done=True, ok=False, summary='есть ошибки', finished=1060.0)
        for now in (1100.0, 5000.0):
            self.assertIn('1 мин 00 с', monitor.describe(done, now=now, alive=False)['stage'])
        folder = Path(tempfile.mkdtemp())
        p = progress.Progress(folder, run_id=1, issue='утро', attempt=1, attempts=3)
        p.finish(True, 'ok')
        self.assertIn('finished', progress.read_json(folder / 'status.json'))
        q = progress.Progress(folder, run_id=2, issue='утро', attempt=1, attempts=3)
        progress.close_status(folder, False, 'упал')
        self.assertIn('finished', progress.read_json(folder / 'status.json'))

    def test_what_next_line_explains_the_end(self):
        # 04.12: окно с итогом висело, и было непонятно, идёт ли что-то и что дальше
        ok = dict(self.STATUS, done=True, ok=True, summary='Письмо отправлено', finished=1100.0)
        self.assertEqual(monitor.describe(ok, now=1110.0, alive=False, close_in=45)['next'],
                         'Выпуск закончен. Окно закроется само через 45 с')
        bad = dict(ok, ok=False)
        self.assertIn('сейчас ничего не выполняется', monitor.describe(bad, now=1110.0, alive=False)['next'])
        told = dict(bad, next='Следующая попытка около 17:40 (попытка 2 из 3)')
        self.assertEqual(monitor.describe(told, now=1110.0, alive=False)['next'], told['next'])
        cut = monitor.describe(self.STATUS, now=1110.0, alive=False)
        self.assertIn('через 20 минут', cut['next'])
        self.assertEqual(monitor.describe(self.STATUS, now=1110.0, alive=True)['next'], '')

    def test_send_stage_is_not_interrupted(self):
        self.assertFalse(monitor.may_kill(dict(self.STATUS, stage='send')))
        self.assertTrue(monitor.may_kill(self.STATUS))


class PercentTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_plan_uses_durations_of_previous_runs(self):
        progress.write_json(self.folder / 'durations.json', {'TG · wntdan': 2, 'LinkedIn · Публикации': 300})
        p = progress.Progress(self.folder, run_id=1, issue='вечер', attempt=1, attempts=3)
        p.plan(['TG · wntdan', 'LinkedIn · Публикации'])
        plan = dict(p.data['plan'])
        self.assertEqual(plan['LinkedIn · Публикации'], 300)
        self.assertIn('Отбор', plan)
        self.assertTrue(p.data['history'])

    def test_percent_and_time_left_follow_weights(self):
        status = {'issue': 'вечер', 'started': 0.0, 'stage': 'collect', 'current': 'LinkedIn', 'current_started': 90.0,
                  'history': True, 'done': False,
                  'plan': [['TG', 60], ['LinkedIn', 300], ['Отбор', 30], ['Отправка письма', 10]],
                  'sources': [{'label': 'TG', 'new': 1, 'error': None, 'warning': None, 'seconds': 60}]}
        view = monitor.describe(status, now=240.0, alive=True)  # LinkedIn идёт 150 с из 300
        self.assertEqual(view['percent'], 52)  # (60 + 150) / 400
        self.assertIn('52%', view['progress'])
        self.assertIn('осталось ~4 мин', view['progress'])  # 400 - 210 = 190 с

    def test_first_run_shows_percent_without_time_estimate(self):
        status = {'issue': 'утро', 'started': 0.0, 'stage': 'collect', 'current': 'B', 'current_started': 5.0,
                  'history': False, 'done': False, 'plan': [['A', 10], ['B', 10], ['Отбор', 10], ['Отправка письма', 10]],
                  'sources': [{'label': 'A', 'new': 0, 'error': None, 'warning': None, 'seconds': 5}]}
        view = monitor.describe(status, now=6.0, alive=True)
        self.assertEqual(view['percent'], 27)
        self.assertNotIn('осталось', view['progress'])

    def test_finish_remembers_durations_for_next_estimate(self):
        progress.write_json(self.folder / 'durations.json', {'A': 100})
        p = progress.Progress(self.folder, run_id=1, issue='утро', attempt=1, attempts=3)
        p.plan(['A'])
        p.source('A')
        p.data['current_started'] -= 50  # источник шёл 50 с
        p.source_done('A', 0)
        p.stage('select')
        p.stage('send')
        p.finish(True, 'ok')
        saved = progress.read_json(self.folder / 'durations.json')
        self.assertAlmostEqual(saved['A'], 75, delta=1)  # среднее старого и нового
        self.assertIn('Отбор', saved)


if __name__ == '__main__':
    unittest.main()
