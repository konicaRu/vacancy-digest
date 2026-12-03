"""HireHi (hirehi.ru): открытые страницы удалёнки по ролям; MCP/API только в PRO — не используем (решение 02.12)."""
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from vd.classify import prefilter
from vd.models import SourceError
from vd.sources import hirehi

FX = Path(__file__).parent / 'fixtures' / 'hirehi'
URL = 'https://hirehi.ru/remote-product-analyst-jobs'


def read(name):
    return (FX / name).read_text(encoding='utf-8')


def items():
    return hirehi.parse_page(read('list.html'), URL)[0]


def by_id(external_id):
    return next(i for i in items() if i.external_id == external_id)


class HirehiListTests(unittest.TestCase):
    def test_no_next_page_once_the_page_reaches_older_posts(self):
        # Список «новые сверху», 51 карточка — это ~2 недели: дальше первой страницы листать незачем,
        # иначе каждый выпуск предупреждал бы о лимите страниц.
        with mock.patch.object(hirehi, '_now', return_value=datetime(2026, 12, 2, 12, tzinfo=timezone.utc)):
            self.assertIsNone(hirehi.parse_page(read('list.html'), URL)[1])

    def test_cards_date_grade_format_and_next_page(self):
        with mock.patch.object(hirehi, '_now', return_value=datetime(2026, 11, 20, 12, tzinfo=timezone.utc)):
            found, next_url = hirehi.parse_page(read('list.html'), URL)
        self.assertEqual(len(found), 51)
        first = by_id('324019')
        self.assertEqual(first.url, 'https://hirehi.ru/analytics/produktovyi-analitik-tarifov-i-uslug-324019')
        self.assertEqual(first.hint_title, 'продуктовый аналитик тарифов и услуг')
        self.assertEqual(first.employer, 'Tele2/Altel')
        self.assertEqual(first.published_at.date().isoformat(), '2026-12-02')
        self.assertIn('middle', first.text)
        self.assertIn('удалённо', first.text)
        self.assertIsNone(first.remote_format)  # просто «удалённо» — страну видно только в карточке
        self.assertEqual(next_url, 'https://hirehi.ru/remote-product-analyst-jobs?page=2')

    def test_remote_from_russia_label_is_trusted(self):
        self.assertTrue(by_id('312808').remote_format)  # «удалённо по РФ»

    def test_page_without_cards_is_an_error(self):
        with self.assertRaises(SourceError):
            hirehi.parse_page('<html><body>Технические работы</body></html>', URL)


class HirehiDetailTests(unittest.TestCase):
    def test_hh_vacancy_is_marked_for_the_hh_rule(self):
        item = hirehi.parse_detail(read('detail_hh.html'), by_id('324019'))
        self.assertIn('Расчет и защита бизнес-кейсов', item.text)
        self.assertEqual(prefilter(item), 'ссылка на hh.ru')  # «Отклик на hh» — откликаюсь на hh сам

    def test_remote_limited_to_another_country_is_shown_not_trusted(self):
        found = hirehi.parse_page(read('list.html'), URL)[0]
        other = next(i for i in found if i.external_id == '324019')
        other.hint_title, other.external_id = 'data analyst - fraud', '323183'
        item = hirehi.parse_detail(read('detail_other.html'), other)
        self.assertIn('Удалённо: только Portugal', item.text)
        self.assertIsNone(item.remote_format)
        self.assertEqual(prefilter(item), 'вакансия на английском')  # решение 03.12

    def test_remote_in_russia_from_job_posting(self):
        html = read('detail_hh.html').replace('"name": "Kazakhstan"', '"name": "Russia"')
        self.assertTrue(hirehi.parse_detail(html, by_id('324019')).remote_format)

    def test_wrong_card_is_rejected(self):
        with self.assertRaises(SourceError):
            hirehi.parse_detail(read('detail_hh.html'), by_id('312808'))


if __name__ == '__main__':
    unittest.main()
