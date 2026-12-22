"""Страница работодателя в LinkedIn (22.12, Магнит OMNI): посты не повторяют вакансии его карьерного сайта."""
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from vd import duplicates
from vd.models import Item, Verdict
from vd.sources import linkedin_posts as lp

NOW = datetime(2026, 12, 22, 9)
PAGE = 'https://www.linkedin.com/company/magnit-omni/'
ENTRY = {'name': 'Магнит OMNI', 'url': PAGE, 'employer': 'Магнит OMNI', 'career_site': 'site:magnit'}
DETAILS = ('Анализировать отзывы покупателей, выявлять проблемы, исследовать динамику оценок, тональность, '
           'формировать гипотезы, проводить эксперименты, строить витрины, автоматизировать отчётность, '
           'находить закономерности, готовить рекомендации бизнесу.')


def site_card(title, key='3104', text=DETAILS, bucket='main'):
    item = Item('site:magnit', 'site', key, f'https://magnit.tech/vacancies/{key}', text, employer='Магнит Tech')
    return Verdict(item=item, title=title, company='Магнит Tech', is_vacancy=True, bucket=bucket,
                   remote_from_russia='yes')


def page_post(title, text='Ищем в команду. Удалённо из РФ.', career_site='site:magnit', key='7529156726835658753'):
    item = Item('linkedin:posts', 'linkedin_posts', key,
                f'https://www.linkedin.com/feed/update/urn:li:activity:{key}/', text,
                employer='Магнит OMNI', career_site=career_site)
    return Verdict(item=item, title=title, is_vacancy=True, bucket='main', remote_from_russia='yes')


def sent(title, days_ago, key='3104', **extra):
    at = (NOW - timedelta(days=days_ago)).isoformat()
    url = f'https://magnit.tech/vacancies/{key}'
    return dict(dict(key='old' + key, entity_id='entity' + key, title=title, company='Магнит Tech', url=url,
                     source='site:magnit', identity=duplicates.identity(url), text='', grade='unknown',
                     first_seen=at, reported_at=at, status='new'), **extra)


class CollectTests(unittest.TestCase):
    def collect(self, text):
        commands = []
        key = '7529156726835658753'

        def request(command):
            commands.append(command)
            return {'posts': [dict(id=key, url=f'https://www.linkedin.com/feed/update/urn:li:activity:{key}/',
                                   author='Магнит OMNI', text=text, complete=True, links=[],
                                   published_at=NOW.isoformat())], 'complete': True, 'errors': []}
        cfg = {'recruiters': [ENTRY], 'lookback_days_first_run': 7,
               'aggregator_max_posts': 60, 'aggregator_max_scrolls': 10, 'aggregator_timeout_sec': 600,
               'recruiters_timeout_sec': 1800}
        return lp.collect(cfg, Path('.'), lambda *_: False, None, request=request, now=NOW), commands[0]

    def test_items_know_employer_and_career_site(self):
        result, _ = self.collect('Ищем аналитиков:\n🔹 Аналитик данных (коммерческая аналитика AdTech)\n'
                                 '🔹 Продуктовый аналитик (reviews)\nв Магнит OMNI')
        self.assertEqual([i.hint_title for i in result.items],
                         ['Аналитик данных (коммерческая аналитика AdTech)', 'Продуктовый аналитик (reviews)'])
        self.assertEqual({(i.employer, i.career_site) for i in result.items}, {('Магнит OMNI', 'site:magnit')})

    def test_page_sorted_by_popularity_is_scrolled_for_a_week(self):
        _, command = self.collect('Ищем: Аналитик данных')
        self.assertEqual((command['days'], command['max_scrolls'], command['max_posts']), (7, 10, 60))


class CareerSiteRepeatTests(unittest.TestCase):
    def test_vacancy_sent_from_site_long_ago_is_not_repeated(self):
        for title in ('Аналитик данных (коммерческая аналитика AdTech)',
                      'Аналитика данных для коммерческой аналитики AdTech'):
            with self.subTest(title=title):
                v = page_post(title)
                duplicates.analyze([v], [sent('Аналитик данных (коммерческая аналитика AdTech)', 60)], NOW)
                self.assertEqual((v.bucket, v.drop_reason), ('drop', 'уже присылал раньше'))
                self.assertEqual(v.duplicate_group, 'entity3104')

    def test_same_issue_keeps_the_site_card(self):
        post, card = page_post('Продуктовый аналитик (Reviews)'), site_card('Продуктовый аналитик (reviews)')
        duplicates.analyze([post, card], [], NOW)
        self.assertEqual((card.bucket, post.bucket), ('main', 'drop'))
        self.assertIn('linkedin:posts', card.also_in)

    def test_site_card_without_remote_hides_the_post(self):
        v = page_post('Аналитик данных (Калькуляторы численности)')
        row = sent(v.title, 40, '3077', reported_at=None, format_restriction=True,
                   observed_at=(NOW - timedelta(days=40)).isoformat())
        duplicates.analyze([v], [row], NOW)
        self.assertEqual(v.drop_reason, 'источник вакансии запрещает удалёнку из РФ')

    def test_new_vacancy_is_kept(self):
        v = page_post('Продуктовый аналитик (Подписка)')
        duplicates.analyze([v], [sent('Продуктовый аналитик (reviews)', 5)], NOW)
        self.assertEqual(v.bucket, 'main')

    def test_general_title_needs_the_same_description(self):
        history = [sent('Аналитик данных', 20, '3120', text=DETAILS)]
        same, other = page_post('Аналитик данных', DETAILS), page_post('Аналитик данных')
        duplicates.analyze([same], history, NOW)
        duplicates.analyze([other], history, NOW)
        self.assertEqual((same.bucket, other.bucket), ('drop', 'main'))

    def test_different_grade_is_another_vacancy(self):
        v = page_post('Продуктовый аналитик (reviews)')
        v.grade = 'senior'
        duplicates.analyze([v], [sent('Продуктовый аналитик (reviews)', 5, grade='middle')], NOW)
        self.assertEqual(v.bucket, 'main')

    def test_other_linkedin_posts_are_compared_as_before(self):
        v = page_post('Продуктовый аналитик (reviews)', career_site=None)
        duplicates.analyze([v], [sent('Продуктовый аналитик (reviews)', 60)], NOW)  # без срока — только страница работодателя
        self.assertEqual(v.bucket, 'main')


if __name__ == '__main__':
    unittest.main()
