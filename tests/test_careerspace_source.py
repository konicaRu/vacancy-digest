"""CareerSpace: robots.txt закрывает поиск и API, поэтому перебираем новые карточки /job/ID сверху вниз
до первой уже просмотренной (решение пользователя 16.12)."""
import unittest
from datetime import datetime, timezone
from pathlib import Path

import requests

from vd.sources import careerspace

FIX = Path(__file__).parent / 'fixtures' / 'careerspace'
JOBS = (FIX / 'jobs.html').read_text(encoding='utf-8')
REMOTE = (FIX / 'job_remote.html').read_text(encoding='utf-8')
OFFICE = (FIX / 'job_office.html').read_text(encoding='utf-8')


def http_error(code):
    response = requests.Response()
    response.status_code = code
    return requests.HTTPError(f'{code} Client Error', response=response)


class ParseTests(unittest.TestCase):
    def test_newest_id_from_jobs_page(self):
        self.assertEqual(careerspace.newest_id(JOBS), 275825)

    def test_card_fields_and_format(self):
        remote = careerspace.parse_card(REMOTE, 275800)
        self.assertEqual((remote.source, remote.external_id), ('site:careerspace', '275800'))
        self.assertEqual(remote.url, 'https://careerspace.app/job/275800')
        self.assertEqual(remote.hint_title, 'ETL разработчик')
        self.assertEqual(remote.employer, 'Альфа-Банк')
        self.assertTrue(remote.remote_format)                          # «Только удаленно»
        self.assertEqual(remote.published_at.isoformat(), '2026-12-16T10:09:44.293000+00:00')
        self.assertIn('Разработка и поддержка BI-решений Банка', remote.text)
        self.assertNotIn('<li>', remote.text)
        self.assertIn('Зарплата 185 000 - 225 000 ₽', remote.text)
        office = careerspace.parse_card(OFFICE, 275825)
        self.assertIs(office.remote_format, False)                     # «Только офис»
        self.assertEqual(office.employer, 'Inventive Retail Group')

    def test_hybrid_card_is_not_remote(self):
        # письма 17–23.12: «офис и удаленно» читалось как удалёнка
        page = REMOTE.replace('Только удаленно', 'Гибридный формат работы (офис и удаленно)')
        self.assertNotEqual(page, REMOTE)
        self.assertIs(careerspace.parse_card(page, 275800).remote_format, False)

    def test_page_without_card_data_is_an_error(self):
        with self.assertRaises(careerspace.SourceError):
            careerspace.parse_card('<html><title>Captcha</title></html>', 1)


class CollectTests(unittest.TestCase):
    def make_fetch(self, cards, calls):
        def fetch(url, **kwargs):
            calls.append(url)
            if url == careerspace.JOBS:
                return JOBS
            card = cards.get(int(url.rsplit('/', 1)[1]))
            if isinstance(card, Exception):
                raise card
            return card
        return fetch

    def test_walks_down_to_first_seen_and_filters_by_title(self):
        analyst = REMOTE.replace('job_name:"ETL разработчик"', 'job_name:"Продуктовый аналитик"')
        cards = {275825: OFFICE, 275824: analyst, 275823: http_error(404), 275822: REMOTE}
        calls = []
        seen = {('site:careerspace', '275821')}
        res = careerspace.collect([careerspace.JOBS], self.make_fetch(cards, calls), lambda s, i: (s, i) in seen, False)
        self.assertIsNone(res.error)
        self.assertEqual([(i.external_id, i.hint_title) for i in res.items], [('275824', 'Продуктовый аналитик')])
        self.assertEqual(sorted(res.seen_ids), ['275822', '275823', '275825'])   # не аналитики и удалённые — запомнить
        self.assertEqual(calls[-1], 'https://careerspace.app/job/275822')        # 275821 уже видели — дальше не идём

    def test_first_run_stops_at_lookback(self):
        old = OFFICE.replace('2026-12-16T12:38:47', '2020-01-01T00:00:00')
        fresh = REMOTE.replace('2026-12-16T10:09:44', datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'))
        calls = []
        res = careerspace.collect([careerspace.JOBS], self.make_fetch({275825: fresh, 275824: old}, calls),
                                  lambda *a: False, True, lookback_days=2)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sorted(res.seen_ids), ['275824', '275825'])

    def test_card_limit_and_failed_cards_are_explained(self):
        cards = {n: REMOTE for n in range(275800, 275826)}
        cards[275825] = requests.ConnectionError('обрыв')
        res = careerspace.collect([careerspace.JOBS], self.make_fetch(cards, []), lambda *a: False, False, max_pages=3)
        self.assertIn('не открылись 1 карточек', res.warning)
        self.assertIn('лимит 3 карточек', res.warning)
        self.assertNotIn('275825', res.seen_ids)                             # не открылась — попробуем снова

    def test_unreachable_site_is_an_error(self):
        def fetch(url, **kwargs):
            raise requests.ConnectionError('TLS handshake timed out')
        res = careerspace.collect([careerspace.JOBS], fetch, lambda *a: False, False)
        self.assertIn('ConnectionError', res.error)


if __name__ == '__main__':
    unittest.main()
