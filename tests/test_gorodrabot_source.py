"""ГородРабот: страницы поиска «удалённый …аналитик» (решение 18.12). Листать и сортировать robots.txt не даёт —
читаем первую страницу, копии одной вакансии по городам склеиваем в одну."""
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from vd.models import SourceError
from vd.sources import gorodrabot

PAGE = (Path(__file__).parent / 'fixtures' / 'gorodrabot' / 'remote.html').read_text(encoding='utf-8')
URL = 'https://russia.gorodrabot.ru/удаленный_аналитик_данных'
NOW = datetime(2026, 12, 18, 12, 0)


class ParseTests(unittest.TestCase):
    def test_city_copies_become_one_vacancy(self):
        dwh, fintech = gorodrabot.parse_page(PAGE, NOW)
        self.assertEqual(dwh.source, 'site:gorodrabot')
        self.assertEqual(dwh.hint_title, 'Senior Аналитик DWH / Аналитик данных (Банковская аналитика)')
        self.assertEqual(dwh.employer, 'Top Selection')
        self.assertEqual(dwh.url, 'https://gorodrabot.ru/advert/1188937322/'
                                  'senior_analitik_dwh___analitik_dannyih_bankovskaya_analitika_tomsk')
        self.assertTrue(dwh.remote_format)                              # значок «Удалённая работа»
        self.assertIn('Томск, Балашиха', dwh.text)                      # города копий — одной строкой
        self.assertIn('от 210 000 ₽ до 225 000 ₽', dwh.text)
        self.assertIn('Отличное знание SQL', dwh.text)
        self.assertIn('hirify.me', dwh.text)                            # откуда агрегатор взял вакансию
        self.assertEqual(dwh.published_at, NOW - timedelta(hours=3))    # «3 часа назад»
        self.assertEqual(fintech.employer, 'Арт-Финтех')
        self.assertEqual(fintech.published_at, NOW - timedelta(days=30))  # «месяц назад»

    def test_id_is_title_and_company_so_tomorrows_other_city_is_not_new(self):
        first = gorodrabot.parse_page(PAGE, NOW)[0]
        reordered = PAGE.replace('advert/1188937322', 'advert/1')
        self.assertEqual(gorodrabot.parse_page(reordered, NOW)[0].external_id, first.external_id)

    def test_without_remote_badge_is_not_remote(self):
        page = PAGE.replace('snippet__badge_remote', 'snippet__badge_other')
        self.assertIs(gorodrabot.parse_page(page, NOW)[0].remote_format, False)

    def test_relative_dates(self):
        cases = {'5 минут назад': timedelta(minutes=5), '1 час назад': timedelta(hours=1),
                 'вчера': timedelta(days=1), '2 дня назад': timedelta(days=2), '3 недели назад': timedelta(weeks=3),
                 '2 месяца назад': timedelta(days=60), 'когда-то': None}
        for text, delta in cases.items():
            with self.subTest(text=text):
                self.assertEqual(gorodrabot.ago(text, NOW), NOW - delta if delta else None)

    def test_unknown_page_is_an_error_and_empty_search_is_not(self):
        with self.assertRaises(SourceError):
            gorodrabot.parse_page('<html><title>VPN detected</title></html>', NOW)
        self.assertEqual(gorodrabot.parse_page('<html>По вашему запросу ничего не найдено</html>', NOW), [])


class CollectTests(unittest.TestCase):
    def test_pages_are_read_once_and_seen_and_duplicates_are_skipped(self):
        calls = []
        fetch = lambda url, **kw: calls.append(url) or PAGE
        dwh_id = gorodrabot.parse_page(PAGE, NOW)[0].external_id
        res = gorodrabot.collect([URL, URL + '_2'], fetch, lambda s, i: (s, i) == ('site:gorodrabot', dwh_id), False)
        self.assertIsNone(res.error)
        self.assertEqual(calls, [URL, URL + '_2'])                        # только первая страница каждого поиска
        self.assertEqual([i.employer for i in res.items], ['Арт-Финтех'])  # одна, хоть и на двух страницах

    def test_first_run_remembers_old_without_sending(self):
        res = gorodrabot.collect([URL], lambda url, **kw: PAGE, lambda *a: False, True, lookback_days=14)
        self.assertEqual([i.employer for i in res.items], ['Top Selection'])
        self.assertEqual(len(res.seen_ids), 1)                            # «месяц назад» — запомнена, не прислана

    def test_failure_is_reported(self):
        def fetch(url, **kw):
            raise TimeoutError('сайт не ответил')
        self.assertIn('TimeoutError', gorodrabot.collect([URL], fetch, lambda *a: False, False).error)


if __name__ == '__main__':
    unittest.main()
