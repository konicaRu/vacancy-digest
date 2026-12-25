"""Требуется опыт бизнес- или системного аналитика — не подходит (22.12, просьба пользователя)."""
import unittest

from vd.classify import decide, other_experience, title_match
from vd.models import Item, Verdict

DROP = (
    '• От 5 лет опыта работы техническим, бизнес- или системным аналитиком',            # Andersen Lab, 22.12
    'Имеете опыт работы системным аналитиком в проектах DWH с самостоятельным ведением задач',   # RWB, 21.12
    'опыт работы в роли Системным/Бизнес-аналитиком в продуктовой команде от 1-го года',
    'Требования: Опыт в системном анализе от 3 лет ; опыт с BPMSoft обязателен',
    'От 5 лет опыта в аналитике и проектировании; от 3 лет — в бизнес-анализе и проектировании систем.',
    'От двух лет опыта в бизнес-анализе и DWH.',
    '— От 4 лет опыта работы системным аналитиком/',
    'Опыт работы бизнес аналитиком от 3-х лет',
    '3+ years of experience as a Business Analyst',
    'Experience in business analysis or systems analysis',
)
KEEP = (
    'Опыт работы от 3 лет на позиции аналитика данных, бизнес-аналитика или\nсистемного аналитика.',
    'От трёх лет опыта в бизнес-, системной аналитике или аналитике данных.',
    'Опыт работы продуктовым или системным аналитиком от 2 лет',
    '— имеешь опыт работы продуктовым, бизнес- или системным аналитиком в смежной роли;',   # Магнит, offersanalysis/431
    'опыт работы аналитиком / бизнес-аналитиком или в смежных ролях от 2 лет',
    'желателен опыт от 1–2 лет в тест- или QA-анализе, бизнес-анализе либо тестировании',
    'Будет плюсом:\n— Опыт работы системным аналитиком',
    'Будет плюсом: SQL, опыт работы бизнес-аналитиком',
    'Опыт работы с бизнес-аналитиками и разработчиками',
    'Есть опыт взаимодействия с системным аналитиком и командой',
    'Предстоит вместе с бизнес-аналитиками определять, какие данные нужны',
    'Work closely with Data Engineers, Business Analysts. 5 years of experience with SQL',
    'Experience as a Data Analyst or Business Analyst',
    'Опыт работы BI-, data- или бизнес-аналитиком от 3 лет',
    'They deliver interactive learning experiences in data, people, business analysis',
    '1-3 года Power BI SQL Английский язык Бизнес-анализ Документация Требований',
    'Опыт с SQL от 3 лет. Понимание принципов системного анализа',
    'Аналитик данных. Опыт с SQL\n---\nКонтекст (пост-подборка, где была ссылка):\nОпыт работы системным аналитиком',
)


class ExperienceTests(unittest.TestCase):
    def test_required_experience_is_found(self):
        for text in DROP:
            with self.subTest(text=text):
                self.assertTrue(other_experience(text))

    def test_mentions_and_alternatives_are_kept(self):
        for text in KEEP:
            with self.subTest(text=text):
                self.assertEqual(other_experience(text), '')

    def test_requirement_after_optional_section_is_still_found(self):
        self.assertTrue(other_experience('Будет плюсом:\n— Python\nТребования:\n— Опыт работы системным аналитиком'))

    def test_vacancy_is_dropped_with_the_quote_as_reason(self):
        item = Item('tg:x', 'telegram', '1', 'https://t.me/x/1', 'Технический аналитик. Удалённо из РФ.\n' + DROP[0])
        v = decide(Verdict(item=item, is_vacancy=True, title='Технический аналитик', role='data_analyst',
                           remote_from_russia='yes'), {})
        self.assertEqual(v.bucket, 'drop')
        self.assertIn('опыт бизнес-/системного аналитика', v.drop_reason)
        self.assertIn('системным аналитиком', v.drop_reason)

    def test_latin_letter_does_not_hide_a_stop_word(self):
        # 16.12: «Senior+ Cистемный аналитик (Blockchain)» — первая «C» латинская
        queries = [{'include': ['аналитик'], 'exclude': ['системный', 'dwh']}]
        self.assertEqual(title_match('Senior+ Cистемный аналитик (Blockchain)', queries), 'стоп-слово в должности: системный')
        self.assertEqual(title_match('Аналитик DWH', queries), 'стоп-слово в должности: dwh')
        self.assertEqual(title_match('Аналитик CRM', queries), '')


if __name__ == '__main__':
    unittest.main()
