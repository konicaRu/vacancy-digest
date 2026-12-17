"""Работа России: открытый API opendata.trudvsem.ru (без ключа). Отвечает медленно — 30–40 с на страницу."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from vd.models import SourceError
from vd.sources import trudvsem

PAGE = (Path(__file__).parent / 'fixtures' / 'trudvsem' / 'page.json').read_text(encoding='utf-8')
URL = trudvsem.API + '?text=аналитик'


class ParseTests(unittest.TestCase):
    def test_api_page_becomes_items(self):
        items, total = trudvsem.parse_page(PAGE)
        remote, office = items
        self.assertEqual(total, 2)
        self.assertEqual((remote.source, remote.external_id), ('site:trudvsem', '511c3618-698b-11f1-b58e-dd53c9fce633'))
        self.assertTrue(remote.url.startswith('https://trudvsem.ru/vacancy/card/'))
        self.assertEqual(remote.hint_title, 'Аналитик данных')
        self.assertEqual(remote.employer, 'ООО "ВК-ИТ"')
        self.assertTrue(remote.remote_format)                      # «Дистанционная (удаленная) работа»
        self.assertIs(office.remote_format, False)                 # тип занятости не «дистанционная» — не удалёнка
        data = json.loads(PAGE)
        data['results']['vacancies'][1]['vacancy']['duty'] += ' Работа в офисе, контакт с клиентами удаленный.'
        self.assertIs(trudvsem.parse_page(json.dumps(data))[0][1].remote_format, False)  # текст не в счёт — только поле
        self.assertEqual(office.published_at.isoformat(), '2026-12-14T15:00:21+03:00')
        self.assertIn('от 100000 ₽', office.text)
        self.assertIn('Обязанности:', office.text)

    def test_quota_places_are_dropped(self):
        # Квотируемое место (для инвалидов и др. льготных категорий) — не для всех соискателей (решение 17.12)
        data = json.loads(PAGE)
        data['results']['vacancies'][0]['vacancy']['workPlaceType'] = {
            'workPlaceOrdinary': False, 'workPlaceQuota': True, 'workPlaceSocialProtected': ['Инвалид']}
        data['results']['vacancies'][1]['vacancy']['workPlaceType'] = {'workPlaceOrdinary': True, 'workPlaceQuota': False}
        items, total = trudvsem.parse_page(json.dumps(data))
        self.assertEqual([i.external_id for i in items], ['f004be64-f7b5-11f1-9a49-61e2299cefc7'])
        self.assertEqual(total, 2)

    def test_broken_answers(self):
        data = json.loads(PAGE)
        bad_link = json.loads(PAGE)
        bad_link['results']['vacancies'][0]['vacancy']['vac_url'] = 'https://evil.test/x'
        for bad in ('<html>', '{}', json.dumps(bad_link), json.dumps(dict(data, results={'vacancies': [{'vacancy': {}}]}))):
            with self.subTest(bad=bad[:30]), self.assertRaises(SourceError):
                trudvsem.parse_page(bad)

    def test_empty_result_has_no_vacancies_key(self):
        self.assertEqual(trudvsem.parse_page(json.dumps({'status': '200', 'meta': {'total': 0}, 'results': {}})), ([], 0))


class CollectTests(unittest.TestCase):
    def test_window_paging_timeout_and_seen(self):
        calls = []

        def fetch(url, timeout=None):
            calls.append((url, timeout))
            data = json.loads(PAGE)
            data['meta']['total'] = 3
            if parse_qs(urlsplit(url).query)['offset'] == ['1']:
                data['results']['vacancies'] = data['results']['vacancies'][:1]
            return json.dumps(data)
        seen = {('site:trudvsem', 'f004be64-f7b5-11f1-9a49-61e2299cefc7')}
        res = trudvsem.collect([URL], fetch, lambda s, i: (s, i) in seen, False, page_size=2)
        self.assertIsNone(res.error)
        self.assertEqual([i.external_id for i in res.items], ['511c3618-698b-11f1-b58e-dd53c9fce633'])
        query = [parse_qs(urlsplit(u).query) for u, _ in calls]
        self.assertEqual([q['offset'] for q in query], [['0'], ['1']])     # offset — номер страницы
        self.assertEqual(query[0]['text'], ['аналитик'])
        since = datetime.strptime(query[0]['modifiedFrom'][0], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        self.assertAlmostEqual((datetime.now(timezone.utc) - since) / timedelta(days=1), trudvsem.WINDOW_DAYS, delta=0.01)
        self.assertEqual(calls[0][1], trudvsem.TIMEOUT)

    def test_first_run_window_is_lookback(self):
        calls = []
        fetch = lambda url, timeout=None: calls.append(url) or json.dumps({'meta': {'total': 0}, 'results': {}})
        trudvsem.collect([URL], fetch, lambda *a: False, True, lookback_days=14)
        since = parse_qs(urlsplit(calls[0]).query)['modifiedFrom'][0]
        self.assertEqual(since[:10], (datetime.now(timezone.utc) - timedelta(days=14)).strftime('%Y-%m-%d'))

    def test_page_limit_is_explained(self):
        fetch = lambda url, timeout=None: json.dumps(dict(json.loads(PAGE), meta={'total': 999}))
        res = trudvsem.collect([URL], fetch, lambda *a: False, False, max_pages=1, page_size=2)
        self.assertIn('прочитана не целиком', res.warning)


if __name__ == '__main__':
    unittest.main()
