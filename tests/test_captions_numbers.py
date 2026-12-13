"""Turkish captions' numbers (services.captions.numbers_tr)."""

import unittest

from services.captions.numbers_tr import groups, written


class TurkishNumbersTest(unittest.TestCase):
    def check(self, cases):
        for said, shown in cases:
            with self.subTest(said=said):
                self.assertEqual(written(said), shown)

    def test_digits_from_eleven_up(self):
        self.check(
            [
                ("On dört kardeşimiz vefat etti.", "14 kardeşimiz vefat etti."),
                ("on dörtte buluşalım", "14'te buluşalım"),
                ("kırk yıl geçti", "40 yıl geçti"),
                ("Bin beş yüz on yeni çalışan", "1510 yeni çalışan"),
                ("yedi bin civarında ada", "7 bin civarında ada"),
                ("bir milyon kişi", "1 milyon kişi"),
                ("yedi binde", "7 binde"),
                ("iki yüz elli bin kişi", "250 bin kişi"),
                ("iki milyon beş yüz bin lira", "2,5 milyon lira"),
                ("on iki bin beş yüz", "12.500"),
                ("on milyonluk bütçe", "10 milyonluk bütçe"),
                ("iki binde", "2000'de"),
                ("otuzlu yaşlar", "30'lu yaşlar"),
            ]
        )

    def test_years(self):
        self.check(
            [
                ("demek ki iki bin yediden bu tarafa", "demek ki 2007'den bu tarafa"),
                ("savaş bin dokuz yüz on dörtte başladı", "savaş 1914'te başladı"),
                ("iki bin yirmi beş yılında", "2025 yılında"),
            ]
        )

    def test_words_stay_for_ten_and_under(self):
        self.check(
            [
                ("üç kişi geldi, bir tanesi gitti", "üç kişi geldi, bir tanesi gitti"),
                ("beşinci kattayız", "beşinci kattayız"),
                ("iki üç kişi", "iki üç kişi"),
                ("beş on gün", "beş on gün"),
            ]
        )

    def test_units_stay_words(self):
        self.check(
            [
                ("Bir dakika bekle.", "Bir dakika bekle."),
                ("on beş dakika sonra", "15 dakika sonra"),
                ("iki kilo elma", "iki kilo elma"),
            ]
        )

    def test_everyday_words_stay(self):
        self.check(
            [
                ("onu gördüm, ona söyledim", "onu gördüm, ona söyledim"),
                ("yüzü kızardı", "yüzü kızardı"),
                ("yüz yüze konuştuk", "yüz yüze konuştuk"),
                ("arabaya bin", "arabaya bin"),
                ("masanın altında", "masanın altında"),
                ("yemeği on yedi kişi yedi", "yemeği 17 kişi yedi"),
                ("binlerce insan", "binlerce insan"),
                ("Beşiktaş kazandı", "Beşiktaş kazandı"),
                ("yirmi altın", "20 altın"),
            ]
        )

    def test_percent_time_date_decimal(self):
        self.check(
            [
                ("yüzde beş zam geldi", "%5 zam geldi"),
                ("Yüzde yüz eminim", "%100 eminim"),
                ("yüzde on beşi", "%15'i"),
                ("Saat on beş otuzda toplantı var.", "Saat 15.30'da toplantı var."),
                ("saat ikide geldi", "saat 2'de geldi"),
                ("saat onda", "saat 10'da"),
                ("Yirmi üç Nisan'da bayram var", "23 Nisan'da bayram var"),
                ("bir Mayıs", "1 Mayıs"),
                ("beş Mayıs günü", "5 Mayıs günü"),
                ("üç virgül beş puan", "3,5 puan"),
                # the owner, 2026-11-07: yetmek, not 70; a longer number still is
                ("gücünüz yetmiş.", "gücünüz yetmiş."),
                ("ekonomi kaynağınız yetmiş, bu.", "ekonomi kaynağınız yetmiş, bu."),
                ("yetmiş beş yaşında", "75 yaşında"),
                # the owner, 2026-11-07: "86,5000000"
                ("Seksen altı virgül beş milyon oldu.", "86,5 milyon oldu."),
                ("seksen altı virgül beş milyona çıktı", "86,5 milyona çıktı"),
                ("yirmi virgül iki milyar dolar", "20,2 milyar dolar"),
            ]
        )

    def test_ordinals_and_ranges(self):
        self.check(
            [
                ("on birinci sınıf", "11. sınıf"),
                ("on dördüncü kez", "14. kez"),
                ("birinci sırada", "birinci sırada"),
                ("on beş yirmi gün önce", "15-20 gün önce"),
                ("on beş onu gördü", "15 onu gördü"),
            ]
        )

    def test_a_clock_time_after_a_day_is_no_range(self):
        # the owner's TV promo, 2026-11-09: "21-30'da" was written for a time
        self.check(
            [
                ("yeni bölüm pazartesi yirmi bir otuzda", "yeni bölüm pazartesi 21.30'da"),
                ("bu akşam yirmi iki kırk beşte", "bu akşam 22.45'te"),
                ("pazar on bir on beş.", "pazar 11.15."),
                ("bugün iki üç kişi geldi", "bugün iki üç kişi geldi"),
                ("bugün on beş yirmi kişi geldi", "bugün 15-20 kişi geldi"),
            ]
        )

    def test_number_words_the_model_joined_with_a_hyphen(self):
        # the owner's log, 2026-12-12: "20 sekiz-otuz yedi yıllar arasında"
        self.check(
            [
                (
                    "düzenlemeler yapılıyor yirmi sekiz-otuz yedi yıllar arasında.",
                    "düzenlemeler yapılıyor 28-37 yıllar arasında.",
                ),
                ("on-on beş gün sürer", "10-15 gün sürer"),
                ("sekiz-otuz arası", "8-30 arası"),
                ("yirmi-otuzda bir", "20-30'da bir"),
                # ten and under on both sides, and everyday words: as said
                ("üç-dört gün sonra", "üç-dört gün sonra"),
                ("bir-iki kişi", "bir-iki kişi"),
                ("yüz-yüze görüştük", "yüz-yüze görüştük"),
                ("on-line yayın", "on-line yayın"),
                ("“on iki-on beş” dedi", "“12-15” dedi"),
            ]
        )

    def test_a_span_of_years_said_short(self):
        # the same log: "Arkasından 1928 37 arasında"
        self.check(
            [
                (
                    "arkasından bin dokuz yüz yirmi sekiz otuz yedi arasında yol üzerine",
                    "arkasından 1928-37 arasında yol üzerine",
                ),
                ("bin dokuz yüz elli altmış yılları arasında", "1950-60 yılları arasında"),
                # a year and a day, a year and a count: two numbers
                ("iki bin yirmi dört on beş Mart günü", "2024 15 Mart günü"),
                ("bin dokuz yüz yirmi sekiz otuz yedi kişi", "1928 37 kişi"),
                ("bin dokuz yüz elli kırk arasında", "1950 40 arasında"),
            ]
        )

    def test_the_words_written_as_one(self):
        def of(text):
            tokens = text.split(" ")
            return [" ".join(tokens[a:b]) for a, b in groups(tokens)]

        self.assertEqual(
            of("bin altı yüz kırk tarihli ve ardından bin dokuz yüz elli yedide yapılan yol"),
            ["bin altı yüz kırk", "bin dokuz yüz elli yedide"],
        )
        self.assertEqual(of("yirmi sekiz-otuz yedi yıllar arasında"), ["yirmi sekiz-otuz yedi"])
        self.assertEqual(
            of("salı günü saat yirmi otuzda yüzde on beş arttı"),
            ["saat yirmi otuzda", "yüzde on beş"],
        )
        # a clock time with the day that makes it one, a day with its month, a decimal
        self.assertEqual(
            of("yeni bölüm pazartesi yirmi bir otuzda"), ["pazartesi yirmi bir otuzda"]
        )
        self.assertEqual(of("yirmi üç Nisan bayramı"), ["yirmi üç Nisan"])
        self.assertEqual(of("bir Mayıs günü"), ["bir Mayıs"])
        self.assertEqual(of("üç virgül beş puan"), ["üç virgül beş"])
        self.assertEqual(of("on beş yirmi gün önce"), ["on beş yirmi"])
        # one word, or words that stay as said: nothing to keep together
        self.assertEqual(of("kırk yıl geçti, üç kişi geldi, bir iki tane"), [])
        self.assertEqual(of(""), [])

    def test_a_number_the_words_end_with_may_go_on(self):
        def open_from(text):
            tokens = text.split(" ")
            found = [a for a, b in groups(tokens, True) if b > len(tokens)]
            return " ".join(tokens[found[0] :]) if found else None

        # ("... bin dokuz yüz elli", and "yedide" came with the next reading)
        self.assertEqual(open_from("ve ardından bin dokuz yüz elli"), "bin dokuz yüz elli")
        self.assertEqual(open_from("yol üzerinde bin dokuz"), "bin dokuz")
        self.assertEqual(open_from("orada yeni bir"), "bir")
        self.assertEqual(open_from("yarın saat"), "saat")
        self.assertEqual(open_from("yarın saat on beş"), "saat on beş")
        self.assertEqual(open_from("enflasyon yüzde"), "yüzde")
        self.assertEqual(open_from("pazartesi yirmi bir"), "pazartesi yirmi bir")
        # a suffix or a mark ends a number: nothing goes on
        self.assertIsNone(open_from("bin dokuz yüz elli yedide"))
        self.assertIsNone(open_from("tam on dört."))
        self.assertIsNone(open_from("on birinci"))
        self.assertIsNone(open_from("yeni bir mücadele"))
        self.assertIsNone(open_from(""))
        # and what is known to follow is told as before
        self.assertEqual(groups("kırk yıl".split(" "), True), [])

    def test_a_text_cut_outside_those_words_is_written_the_same(self):
        text = (
            "bin altı yüz kırk tarihli bin dokuz yüz otuz yedideki ve ardından bin dokuz yüz "
            "elli yedide yapılan yol saat yirmi otuzda yüzde on beş yirmi üç Nisan"
        )
        tokens = text.split(" ")
        inside = {i for a, b in groups(tokens) for i in range(a + 1, b)}

        def cut_at(cut):
            return written(" ".join(tokens[:cut])) + " " + written(" ".join(tokens[cut:]))

        for cut in set(range(1, len(tokens))) - inside:
            with self.subTest(cut=cut):
                self.assertEqual(cut_at(cut), written(text))
        # and inside them it is not ("... 1950" / "yedide yapılan", as the log had it)
        self.assertIn("ardından 1950 yedide yapılan", cut_at(tokens.index("yedide")))
        self.assertIn(tokens.index("yedide"), inside)

    def test_punctuation_and_spacing(self):
        self.check(
            [
                ("Kaç yaşındasın? On dokuz.", "Kaç yaşındasın? 19."),
                ("“on iki” dedi", "“12” dedi"),
                ("on, beş", "on, beş"),
                ("", ""),
            ]
        )


if __name__ == "__main__":
    unittest.main()
