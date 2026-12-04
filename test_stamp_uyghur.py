import unittest

from stamp_uyghur import generate_uyghur_draft


class UyghurDraftTests(unittest.TestCase):
    def test_company_name_with_brand_and_longest_matching_terms(self):
        self.assertEqual(generate_uyghur_draft("霍尔果斯市虚构网络科技有限公司"),
                         "قورغاس شەھىرى شۈگوۋ تور تېخنىكىسى چەكلىك شىركىتى")
        self.assertEqual(generate_uyghur_draft("新疆虚构科技股份有限公司"),
                         "شىنجاڭ شۈگوۋ پەن-تېخنىكا پاي چەكلىك شىركىتى")

    def test_legal_form_and_mixed_script_trade_names(self):
        self.assertEqual(generate_uyghur_draft("  新疆 Xi-01 & A商贸有限责任公司  "),
                         "شىنجاڭ Xi-01 & A سودا چەكلىك مەسئۇلىيەت شىركىتى")
        self.assertEqual(generate_uyghur_draft("ئۈرۈمچى ABC"), "ئۈرۈمچى ABC")

    def test_unknown_brands_are_transcribed_without_omitting_or_truncating(self):
        self.assertEqual(generate_uyghur_draft("按需"), "ئەنشۈ")
        self.assertEqual(generate_uyghur_draft("网洞"), "ۋاڭدۇڭ")
        self.assertEqual(generate_uyghur_draft("风" * 48), "فېڭ" * 48)
