"""jabka.work: вакансии из США не нужны (29.12, просьба пользователя). Страна — из данных страницы (countries)."""
import unittest

from vd.sources import jabka


def page(*cards):
    """cards: (slug, подпись карточки, коды стран) — вёрстка и данные как в живой выдаче 29.12."""
    links = ''.join(f'<a href="/jobs/{slug}"><span>Аналитик {slug[:3]}</span><span>·</span><span>{label}</span>'
                    '<span>·</span><span>удаленка</span></a>' for slug, label, _ in cards)
    data = ''.join('{\\"id\\":\\"x\\",\\"slug\\":\\"%s\\",\\"company\\":{\\"slug\\":\\"acme\\"},\\"regions\\":[],'
                   '\\"countries\\":[%s],\\"cities\\":[]}' % (slug, ','.join(
                       '{\\"code\\":\\"%s\\",\\"name\\":\\"x\\"}' % code for code in codes))
                   for slug, _, codes in cards if codes is not None)
    return f'<html>{links}<script>self.__next_f.push([1,"{data}"])</script></html>'


PAGE = page(('usa-analitik-openlane-20261229-aifn', 'США', ['US']),
            ('mia-analitik-wfs-corp-20261226-g0tn', 'Майами', ['US']),               # в подписи только город
            ('trm-analitik-trm-labs-20261223-gqn7', 'США', ['US', 'SG', 'GB', 'KR']),
            ('rus-analitik-ozon-20261229-aaaa', 'Россия', ['RU']),
            ('mix-analitik-globex-20261229-bbbb', 'США', ['US', 'RU']),              # можно и из России
            ('med-analitik-medvidi-20261210-ot0r', 'HealthTech', []),                # компания из США, страна не указана
            ('kaz-analitik-indrive-20261221-z42t', 'Казахстан', ['KZ']))


class JabkaUsaTests(unittest.TestCase):
    def collect(self, html, seen=lambda s, e: False, **kwargs):
        return jabka.collect(['https://jabka.work/?search=x'], lambda url: html, seen, first_run=False,
                             max_pages=1, **kwargs)

    def test_usa_cards_are_dropped_and_remembered(self):
        with self.assertLogs('digest', 'INFO') as log:
            res = self.collect(PAGE)
        self.assertEqual([i.external_id[:3] for i in res.items], ['rus', 'mix', 'med', 'kaz'])
        self.assertEqual([i[:3] for i in res.seen_ids], ['usa', 'mia', 'trm'])
        self.assertIn('из США: 3', ' '.join(log.output))

    def test_seen_usa_card_is_not_counted_again(self):
        self.assertEqual(self.collect(PAGE, lambda s, e: True).seen_ids, [])

    def test_label_is_used_when_page_has_no_country_data(self):
        html = page(('usa-analitik-openlane-20261229-aifn', 'США', None), ('rus-analitik-ozon-20261229-aaaa', 'Россия', None))
        self.assertEqual([i.external_id[:3] for i in self.collect(html).items], ['rus'])

    def test_usa_in_title_is_not_the_country(self):
        html = page(('tit-analitik-rynka-20261229-cccc', 'FinTech', [])).replace('Аналитик tit', 'Аналитик рынка США')
        self.assertEqual(len(self.collect(html).items), 1)


if __name__ == '__main__':
    unittest.main()
