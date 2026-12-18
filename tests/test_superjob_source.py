"""SuperJob: официальный API (api.superjob.ru, ключ приложения в secrets.env). Сайт отвечает программам капчей."""
import json
import unittest
from datetime import datetime
from pathlib import Path

from vd.models import SourceError
from vd.sources import superjob

PAGE = (Path(__file__).parent / 'fixtures' / 'superjob' / 'page0.json').read_text(encoding='utf-8')
URL = superjob.API + '?keyword=%D0%B0%D0%BD%D0%B0%D0%BB%D0%B8%D1%82%D0%B8%D0%BA&count=100&page=0'


class ParseTests(unittest.TestCase):
    def test_api_page_becomes_items_with_full_text(self):
        items, next_url = superjob.parse_page(PAGE, URL)
        first, second = items
        self.assertEqual(first.source, 'site:superjob')
        self.assertEqual(first.external_id, '50123456')
        self.assertEqual(first.url, 'https://www.superjob.ru/vakansii/produktovyj-analitik-50123456.html')
        self.assertEqual(first.hint_title, 'Продуктовый аналитик')
        self.assertEqual(first.employer, 'ООО Пример')
        self.assertTrue(first.remote_format)                      # place_of_work 2 — удалённо
        self.assertIs(second.remote_format, False)                # «на территории работодателя», удалёнки в тексте нет
        data = json.loads(PAGE)
        data['objects'][1]['place_of_work'] = {'id': 0, 'title': 'Не имеет значения'}
        self.assertIsNone(superjob.parse_page(json.dumps(data), URL)[0][1].remote_format)
        self.assertEqual(first.published_at, datetime.fromtimestamp(1797300000))
        self.assertIn('A/B-тесты, метрики продукта', first.text)   # HTML описания — в текст
        self.assertNotIn('<li>', first.text)
        self.assertIn('от 200 000 ₽', first.text)
        self.assertIn('Опыт SQL от 2 лет', second.text)
        self.assertIn('page=1', next_url)

    def test_remote_tag_filter_marks_every_vacancy_remote(self):
        # Фильтр сайта «Удалённая работа» = work_format_tag 81; place_of_work у таких часто «на территории» (17.12)
        tagged = URL + '&work_format_tag%5B0%5D=81'
        items, next_url = superjob.parse_page(PAGE, tagged)
        self.assertEqual([i.remote_format for i in items], [True, True])
        self.assertIn('work_format_tag%5B0%5D=81', next_url)              # фильтр сохраняется при листании
        self.assertIn('page=1', next_url)
        other = URL + '&work_format_tag%5B0%5D=80'                         # 80 — офис: тег не удалёнки ничего не решает
        self.assertIs(superjob.parse_page(PAGE, other)[0][1].remote_format, False)

    def test_last_page_and_broken_answers(self):
        data = json.loads(PAGE)
        self.assertIsNone(superjob.parse_page(json.dumps(dict(data, more=False)), URL)[1])
        for bad in ('<html>Captcha</html>', '{}', json.dumps(dict(data, objects=[{}])),
                    json.dumps(dict(data, objects=[dict(data['objects'][0], link='https://evil.test/x')]))):
            with self.subTest(bad=bad[:40]), self.assertRaises(SourceError):
                superjob.parse_page(bad, URL)


class CollectTests(unittest.TestCase):
    def test_key_goes_in_header_seen_are_skipped_and_first_run_keeps_recent(self):
        calls = []

        def fetch(url, headers=None):
            calls.append((url, headers))
            return json.dumps(dict(json.loads(PAGE), more=False))
        seen = {('site:superjob', '50123457')}
        result = superjob.collect([URL], fetch, lambda s, i: (s, i) in seen, True, lookback_days=36500,
                                  api_key='secret-key')
        self.assertIsNone(result.error)
        self.assertEqual([i.external_id for i in result.items], ['50123456'])
        self.assertEqual(calls[0][1], {'X-Api-App-Id': 'secret-key'})
        self.assertNotIn('secret-key', calls[0][0])                # ключ не в адресе (адреса пишутся в лог)

    def test_old_vacancies_on_first_run_are_remembered_not_sent(self):
        fetch = lambda url, headers=None: json.dumps(dict(json.loads(PAGE), more=False))
        result = superjob.collect([URL], fetch, lambda *a: False, True, lookback_days=0, api_key='k')
        self.assertEqual(result.items, [])
        self.assertEqual(sorted(result.seen_ids), ['50123456', '50123457'])

    def test_without_key_says_what_to_do(self):
        result = superjob.collect([URL], lambda *a, **k: self.fail('не должно ходить в сеть'),
                                  lambda *a: False, True, api_key='')
        self.assertIn('SUPERJOB_API_KEY', result.error)
        self.assertIn('secrets.env', result.error)


if __name__ == '__main__':
    unittest.main()
