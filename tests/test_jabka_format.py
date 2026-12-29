"""jabka.work: подпись «гибрид»/«офис» — не удалёнка, если удалёнку нельзя выбрать (29.12, решение пользователя)."""
import unittest

from vd.classify import remote_of
from vd.models import Item
from vd.sources import jabka

NOT_REMOTE = (  # описания отправленных вакансий 04–28.12
    ('Москва | · | гибрид', 'Гибкое начало рабочего дня и гибридный формат: удалённая работа, встречи команды или офис в Москве.'),
    ('Кипр | · | офис', 'Работа в офисе в Лимассоле. На время переезда возможна удалённая работа или офис в Сербии.'),
    ('Кипр | · | офис', 'На период переезда возможен удалённый формат или работа из офиса в Сербии.'),
    ('Россия | · | гибрид', 'Анализировать эффективность продуктов банка. Знание SQL.'),
)
CHOICE = (
    ('Россия | · | гибрид', 'Гибридный формат в Москве или удалённую работу.'),
    ('Россия | · | офис', 'Полная занятость. Работа в офисе в Москве или удалённо.'),
    ('Россия | · | офис', 'Работу в офисе, гибридном или удалённом формате.'),
    ('Нидерланды | · | гибрид', 'Формат — гибридный в Амстердаме или удалённый в часовом диапазоне GMT-2—GMT+3.'),
    ('Москва | · | гибрид', 'Удалённо или гибрид, на выбор.'),
)


def card(label, text):
    return Item('site:jabka', 'site', 'x', 'https://jabka.work/jobs/x', 'Аналитик данных\n' + text,
                original_text=f'200K ₽ | Аналитик данных | · | Acme | · | FinTech | {label} | · | 1д | SQL')


class JabkaFormatTests(unittest.TestCase):
    def check(self, label, text):
        item = card(label, text)
        jabka.mark_format([item])
        return item.remote_format, remote_of(item.text, item.remote_format)

    def test_hybrid_or_office_without_choice_is_not_remote(self):
        for label, text in NOT_REMOTE:
            with self.subTest(text=text):
                self.assertEqual(self.check(label, text), (False, 'no'))

    def test_choice_of_remote_is_kept(self):
        for label, text in CHOICE:
            with self.subTest(text=text):
                self.assertEqual(self.check(label, text), (None, 'yes'))

    def test_remote_label_and_words_in_title_are_untouched(self):
        self.assertEqual(self.check('Россия | · | удаленка', 'Удалённая работа, гибкий график.'), (None, 'yes'))
        item = card('удаленка', 'Удалённо')
        item.original_text = 'Аналитик гибрид облаков | · | удаленка | · | 1д'
        jabka.mark_format([item])
        self.assertIsNone(item.remote_format)

    def test_enrich_marks_cards(self):
        item = card(*NOT_REMOTE[0])
        jabka.enrich([item], lambda url: '<html></html>', limit=0)
        self.assertIs(item.remote_format, False)


if __name__ == '__main__':
    unittest.main()
