"""Повторы вакансий между письмами и источниками (22.12): одинаковый текст; та же компания и та же должность."""
import unittest
from datetime import datetime, timedelta

from vd import duplicates
from vd.models import Item, Verdict

NOW = datetime(2026, 12, 22, 9)
PHARMA = '''В команду ищем Senior Data Analyst (Pharma) (remote)
Опыт именно в Pharma обязателен. Уверенная работа с большими данными, продвинутый SQL и Excel, опыт с ClickHouse
или другими колоночными СУБД. Умеете писать SQL самостоятельно, строили отчётность на справочниках и аналитических
агрегатах, можете ставить ТЗ на разработку отчётов, ищете оптимальное решение по скорости и нагрузке на базу.'''
WISEBITS = '''Senior Data Analyst
Удалённо
Wisebits ищет Senior Data Analyst: A/B-тесты, метрики и отчёты на больших данных в ClickHouse.
Переводить бизнес-запросы в метрики и отчёты. Проводить и разбирать A/B-тесты. Строить пайплайны в Airflow и dbt.'''
OTHER = '''Развивать модель прогноза спроса для складов, считать запасы и оборачиваемость товаров, готовить планы закупок
вместе с категорийными менеджерами, автоматизировать еженедельную отчётность, описывать методологию показателей.'''


def vac(source, key, title, text, company=None, grade='unknown', bucket='main', url=None):
    url = url or (f'https://t.me/{source[3:]}/{key}' if source.startswith('tg:') else f'https://jabka.work/jobs/{key}')
    item = Item(source, 'telegram' if source.startswith('tg:') else 'site', key, url, text)
    return Verdict(item=item, title=title, company=company, grade=grade, is_vacancy=True, bucket=bucket,
                   remote_from_russia='yes')


def archive(v, days_ago=1, sent=True):
    """Строка архива так, как её вернёт Store.duplicate_history."""
    at = NOW - timedelta(days=days_ago)
    row = duplicates.analyze([v], [], at)[0]
    if sent:
        row.update(reported_at=at.isoformat(), status='new')
    return row


def after(v, *history):
    rows = duplicates.analyze([v], list(history), NOW)
    return v.drop_reason, rows[0]


class SameTextTests(unittest.TestCase):
    def test_channel_reposting_the_same_text_is_sent_once(self):
        old = archive(vac('tg:Getitrussia', '4861', 'вакансия #Senior', PHARMA))
        reason, row = after(vac('tg:Getitrussia', '4863', 'вакансия #Senior', PHARMA), old)
        self.assertEqual(reason, 'уже присылал раньше')
        self.assertIn('текст', row['repeat']['why'])

    def test_same_text_from_another_source_with_other_title(self):
        old = archive(vac('site:jabka', 'a', 'Data Analyst в фармацевтике', PHARMA, 'confidential'))
        self.assertEqual(after(vac('tg:x', '1', 'Senior Data Analyst', PHARMA + '\nОтклик в личку'), old)[0],
                         'уже присылал раньше')

    def test_same_text_inside_one_issue_is_merged(self):
        a, b = vac('tg:a', '1', 'Senior Data Analyst', PHARMA), vac('tg:b', '2', 'Аналитик', PHARMA)
        duplicates.analyze([a, b], [], NOW)
        kept, = [v for v in (a, b) if v.bucket == 'main']
        gone, = [v for v in (a, b) if v.bucket == 'drop']
        self.assertEqual(gone.drop_reason, 'дубль из другого источника')
        self.assertIn(gone.item.source, kept.also_in)

    def test_two_cards_of_one_employer_site_stay_separate(self):
        def card(n):
            return vac('tg:foranalysts', n, f'Продуктовый аналитик — команда {n}', PHARMA,
                       url=f'https://career.listee-team.com/vacancies/product-analyst-{n}')
        self.assertEqual(after(card('2'), archive(card('3')))[0], '')

    def test_new_card_of_the_site_is_not_hidden_through_an_aggregator(self):
        # VK: карточка 1 → её копия на CareerSpace (скрыта) → новая карточка 2 того же сайта с похожим текстом
        def vk(n):
            return vac('site:vk', n, 'Старший продуктовый аналитик', PHARMA, 'VK / ОК',
                       url=f'https://team.vk.company/vacancy/{n}/')
        first = archive(vk('5001'), days_ago=5)
        _, copy = after(vac('site:careerspace', '9', 'Продуктовый аналитик в ОК', PHARMA, 'VK',
                            url='https://careerspace.app/job/276075'), first)
        self.assertEqual(copy['covered_identity'], first['identity'])
        self.assertEqual(after(vk('55145'), first, copy)[0], '')

    def test_short_or_different_text_is_not_a_repeat(self):
        old = archive(vac('tg:a', '1', 'Аналитик', 'Ищем аналитика. Удалённо. Пишите в личку.'))
        self.assertEqual(after(vac('tg:b', '2', 'Аналитик', 'Ищем аналитика. Удалённо. Пишите в личку.'), old)[0], '')
        old = archive(vac('tg:a', '1', 'Аналитик', PHARMA))
        self.assertEqual(after(vac('tg:b', '2', 'Аналитик', OTHER), old)[0], '')

    def test_month_later_it_may_come_again(self):
        old = archive(vac('tg:a', '1', 'Аналитик', PHARMA), days_ago=31)
        self.assertEqual(after(vac('tg:a', '2', 'Аналитик', PHARMA), old)[0], '')

    def test_never_sent_publication_does_not_hide_a_vacancy(self):
        old = archive(vac('tg:a', '1', 'Аналитик', PHARMA), sent=False)
        self.assertEqual(after(vac('tg:b', '2', 'Аналитик', PHARMA), old)[0], '')

    def test_hidden_repeat_keeps_the_date_of_the_sent_one(self):
        old = archive(vac('tg:a', '1', 'Аналитик', PHARMA), days_ago=5)
        _, hidden = after(vac('tg:b', '2', 'Аналитик', PHARMA), old)
        self.assertEqual(hidden['covered_at'], old['reported_at'])
        self.assertEqual(after(vac('tg:c', '3', 'Аналитик', PHARMA), hidden)[0], 'уже присылал раньше')


class SameCompanyTests(unittest.TestCase):
    def test_company_named_only_in_the_text(self):
        # письмо 22.12, №18: вчера «Senior Data Analyst в Wisebits» из myresume_ru
        old = archive(vac('tg:myresume_ru', '1', 'Senior Data Analyst в Wisebits', OTHER, 'Wisebits'))
        self.assertEqual(after(vac('tg:job_analyst_datascience', '695', 'Senior Data Analyst', WISEBITS), old)[0],
                         'уже присылал раньше')

    def test_company_spelling_and_word_endings(self):
        old = archive(vac('site:youngjunior', '1', 'Аналитик данных (Коммерческая аналитика AdTech)', OTHER, 'MAGNIT TECH'), 19)
        self.assertEqual(after(vac('site:jabka', '2', 'Аналитик данных для коммерческой аналитики AdTech',
                                   'Коротко о роли', 'Магнит OMNI'), old)[0], 'уже присылал раньше')

    def test_other_team_role_grade_or_company_is_kept(self):
        old = archive(vac('tg:a', '1', 'Продуктовый аналитик (Подписка)', OTHER, 'Авито', 'middle'))
        for title, company, grade in (('Продуктовый аналитик (Доставка)', 'Авито', 'middle'),
                                      ('Аналитик данных (Подписка)', 'Авито', 'middle'),
                                      ('Продуктовый аналитик (Подписка)', 'Авито', 'senior'),
                                      ('Продуктовый аналитик (Подписка)', 'Ozon', 'middle'),
                                      ('Продуктовый аналитик (Подписка)', None, 'middle')):
            with self.subTest(title=title, company=company, grade=grade):
                self.assertEqual(after(vac('tg:b', '2', title, PHARMA, company, grade), old)[0], '')

    def test_general_title_is_compared_for_a_week_only(self):
        old = archive(vac('site:youngjunior', '1', 'Аналитик данных', OTHER, 'Авито'), days_ago=22)
        self.assertEqual(after(vac('tg:b', '2', 'Data Analyst', PHARMA, 'Авито'), old)[0], '')

    def test_two_cards_of_one_site_stay_separate(self):
        old = archive(vac('site:habr', '1', 'Продуктовый аналитик', OTHER, 'Top Selection',
                          url='https://career.habr.com/vacancies/1000171148'))
        self.assertEqual(after(vac('site:habr', '2', 'Продуктовый аналитик', PHARMA, 'Top Selection',
                                   url='https://career.habr.com/vacancies/1000171152'), old)[0], '')

    def test_product_name_is_not_a_company(self):
        old = archive(vac('tg:a', '1', 'Data Analyst', OTHER, 'Google'))
        text = OTHER.replace('складов', 'кампаний') and 'Нужен опыт ' + 'и навыки ' * 40 + 'Google Analytics'
        self.assertEqual(after(vac('tg:b', '2', 'Data Analyst', text), old)[0], '')


if __name__ == '__main__':
    unittest.main()
