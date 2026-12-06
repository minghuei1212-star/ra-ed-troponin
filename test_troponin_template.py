"""Synthetic positive/negative controls. No clinical rows or concentrations."""
import unittest
from lab_staging import measured


class TroponinTemplateTest(unittest.TestCase):
    def test_specific_complete_result(self):
        for note in ('<0.037. ABC > 1.2 ng/mL suggests acute MI.',
                     '>3.0 ng/mL. ABC>1.2 ng/mL suggests acute MI.',
                     'less than .037. ABC greater than 1.2 ng / ml suggests acute MI.',
                     ' ≥ 0.037 .\nABC > 1.2 ng/mL  SUGGESTS acute MI.  '):
            with self.subTest(note=note):
                self.assertEqual(measured('', '___', note, '51003'),
                                 (True,'comment_censored_ctnt_template'))

    def test_non_patient_or_incomplete(self):
        suffix='ABC > 1.2 ng/mL suggests acute MI.'
        cases=[('51003','','',suffix), ('51003','','','___ <0.037. '+suffix),
               ('51003','','','0.037. '+suffix), ('51003','','','<0.037. '+suffix+' Corrected.'),
               ('51003','','CANCELLED','<0.037. '+suffix), ('51003','','','CANCELLED; <0.037. '+suffix),
               ('51003','','','<0.037. CONTROL > 1.2 ng/mL suggests acute MI.'),
               ('51003','','','REFERENCE <0.037. '+suffix), ('51003','','','<0.037. TWO WORDS > 1.2 ng/mL suggests acute MI.'),
               ('51003','','','<0.037. ABC > 1.2 ng/mL.'), ('51003','','','<0.037. '+suffix.rstrip('.')),
               ('52642','','','<0.037. '+suffix), ('51002','','','<0.037. '+suffix)]
        for item,num,v,comment in cases:
            with self.subTest(item=item,v=v,comment=comment):
                self.assertFalse(measured(num,v,comment,item)[0])

    def test_conventional_results_unchanged(self):
        self.assertEqual(measured('0.037','0.037','','51003'),(True,'numeric'))
        self.assertEqual(measured('','___','<0.037','51003'),(True,'comment_measurement'))


if __name__=='__main__':
    unittest.main()
