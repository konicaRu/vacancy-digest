"""Работа.ру: внутренний поиск сайта api.rabota.ru/v5/vacancies/search.json (разрешён пользователем 16.12)."""
import json
import unittest
from pathlib import Path

from vd.models import SourceError
from vd.sources import rabota

PAGE = json.loads((Path(__file__).parent / 'fixtures' / 'rabota' / 'search_remote.json').read_text(encoding='utf-8'))
URL = rabota.API + '?query=аналитик&remote=1'


class ParseTests(unittest.TestCase):
    def test_search_answer_becomes_items_with_full_text(self):
        items, total = rabota.parse_page(json.dumps(PAGE), remote=True)
        first = items[0]
        self.assertEqual(total, 6)
        self.assertEqual((first.source, first.external_id), ('site:rabota', '54454428'))
        self.assertEqual(first.url, 'https://www.rabota.ru/vacancy/54454428/')
        self.assertEqual(first.hint_title, 'Системный аналитик SNP')
        self.assertEqual(first.employer, 'ООО "ГРИНВУД"')
        self.assertTrue(first.remote_format)
        self.assertEqual(first.published_at.isoformat(), '2026-12-08T11:57:30+03:00')
        self.assertIn('PostgreSQL', first.text)                # описание из выдачи, без HTML
        self.assertNotIn('<p>', first.text)
        self.assertIn('150 000–250 000 ₽', first.text)
        self.assertIn('Казань', first.text)

    def test_without_remote_filter_office_unless_text_says_remote(self):
        items, _ = rabota.parse_page(json.dumps(PAGE), remote=False)
        self.assertIs(items[0].remote_format, False)
        self.assertIsNone(items[1].remote_format)      # «Системный аналитик amoCRM (удаленно)» — решает разбор

    def test_broken_answers(self):
        for bad in ('<html>403</html>', '{}', json.dumps({'response': {'total': 1, 'vacancies': [{}]}})):
            with self.subTest(bad=bad[:30]), self.assertRaises(SourceError):
                rabota.parse_page(bad, remote=False)


class CollectTests(unittest.TestCase):
    def test_request_body_paging_and_seen(self):
        calls = []

        def fetch(url, json=None):
            calls.append((url, json))
            page = dict(PAGE['response'], total=3)
            if json['request']['offset'] >= 2:
                page['vacancies'] = []
            return __import__('json').dumps({'response': page})
        seen = {('site:rabota', '54207548')}
        res = rabota.collect([URL, rabota.API + '?query=аналитик'], fetch, lambda s, i: (s, i) in seen, False,
                             max_pages=5, page_size=2)
        self.assertIsNone(res.error)
        self.assertEqual([i.external_id for i in res.items], ['54454428'])     # повтор из 2-го запроса не дублируется
        self.assertTrue(res.items[0].remote_format)                            # первым его нашёл запрос «удалённо»
        body = calls[0][1]['request']
        self.assertEqual(body['query'], 'аналитик')
        self.assertEqual(body['filters'], {'schedule_ids': [6]})
        self.assertEqual(body['location'], {'region_id': None})                # вся Россия
        self.assertEqual(body['sort'], {'field': 'date', 'direction': 'desc'})
        self.assertEqual([c[1]['request']['offset'] for c in calls], [0, 2, 0, 2])
        self.assertNotIn('filters', calls[2][1]['request'])

    def test_first_run_keeps_old_out_of_letter(self):
        fetch = lambda url, json=None: __import__('json').dumps({'response': dict(PAGE['response'], total=2)})
        res = rabota.collect([URL], fetch, lambda *a: False, True, lookback_days=0, max_pages=1)
        self.assertEqual(res.items, [])
        self.assertEqual(sorted(res.seen_ids), ['54207548', '54454428'])

    def test_page_limit_is_explained(self):
        fetch = lambda url, json=None: __import__('json').dumps({'response': dict(PAGE['response'], total=99)})
        res = rabota.collect([URL], fetch, lambda *a: False, False, max_pages=1, page_size=2)
        self.assertIn('выдача прочитана не целиком', res.warning)


if __name__ == '__main__':
    unittest.main()
