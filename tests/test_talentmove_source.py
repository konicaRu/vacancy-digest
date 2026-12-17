"""Talent-move: категория «Аналитика» (/job-category/analytics/page/N/ — адреса без «?», robots.txt разрешает)
и карточки /jobs/… с JobPosting. Карточки сайт отдаёт без charset — исправляем кодировку."""
import unittest
from datetime import datetime
from unittest import mock
from pathlib import Path

from vd.models import Item, SourceError
from vd.sources import talentmove

FIX = Path(__file__).parent / 'fixtures' / 'talentmove'
PAGE = (FIX / 'category.html').read_text(encoding='utf-8')
JOB = (FIX / 'job.html').read_text(encoding='utf-8')      # как его отдаёт requests: UTF-8, прочитанный как latin-1
URL = 'https://talent-move.ru/job-category/analytics/page/2/'


class ParseTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(talentmove, 'datetime', wraps=datetime)
        self.addCleanup(patcher.stop)
        patcher.start().now.return_value = datetime(2026, 12, 16)

    def test_category_page(self):
        items, next_url = talentmove.parse_page(PAGE, URL)
        self.assertEqual(len(items), 20)
        self.assertEqual(next_url, 'https://talent-move.ru/job-category/analytics/page/3/')
        product = next(i for i in items if i.external_id == '313212')
        self.assertEqual(product.source, 'site:talentmove')
        self.assertEqual(product.hint_title, 'Продуктовый аналитик eCommerce')
        self.assertEqual(product.employer, 'ROSSKO')
        self.assertEqual(product.published_at.date().isoformat(), '2026-12-15')   # дата из адреса: …-151226-313212
        self.assertIn('Формат: Полностью удаленно', product.text)
        self.assertIsNone(product.remote_format)                                  # «удалённо» бывает из любой страны
        office = next(i for i in items if i.external_id == '313321')
        self.assertIs(office.remote_format, False)
        self.assertIn('США', office.text)
        self.assertEqual(talentmove.parse_page(PAGE, talentmove.START)[1],
                         'https://talent-move.ru/job-category/analytics/page/2/')

    def test_paging_stops_at_cards_older_than_window(self):
        talentmove.datetime.now.return_value = datetime(2026, 12, 20)
        self.assertIsNone(talentmove.parse_page(PAGE, URL)[1])

    def test_category_page_without_charset_is_fixed(self):
        broken = PAGE.encode('utf-8').decode('latin-1')
        items, _ = talentmove.parse_page(broken, URL)
        self.assertIn('Продуктовый аналитик eCommerce', [i.hint_title for i in items])

    def test_empty_page_ends_and_broken_page_is_error(self):
        self.assertEqual(talentmove.parse_page('<div class="archive-grid archive-grid--job"></div>', URL), ([], None))
        with self.assertRaises(SourceError):
            talentmove.parse_page('<html>Just a moment...</html>', URL)

    def test_card_detail_fixes_encoding(self):
        item = Item('site:talentmove', 'site', '314251', 'https://talent-move.ru/jobs/x-161226-314251/', 'Бизнес-аналитик',
                    hint_title='Бизнес-аналитик по AI-трансформации')
        item = talentmove.parse_detail(JOB, item)
        self.assertIn('SM Lab ищет бизнес-аналитика', item.text)
        self.assertIn('Формат: Полностью удаленно', item.text)
        self.assertEqual(item.employer, 'SM Lab')
        self.assertEqual(item.published_at.isoformat(), '2026-12-17T04:35:40+03:00')
        self.assertNotIn('Ð', item.text)

    def test_card_without_posting_is_error(self):
        item = Item('site:talentmove', 'site', '1', 'https://talent-move.ru/jobs/x-1/', 'x')
        with self.assertRaises(SourceError):
            talentmove.parse_detail('<html><body>nothing</body></html>', item)


if __name__ == '__main__':
    unittest.main()
