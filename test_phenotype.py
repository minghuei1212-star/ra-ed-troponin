"""Synthetic unit tests only. No patient records or identifiers."""
import unittest
from phenotype import assess_note


def statuses(text):
    return {hit['status'] for hit in assess_note(text)}


class PhenotypeTest(unittest.TestCase):
    def test_explicit_pmh(self):
        for x in ('PAST MEDICAL HISTORY:\n- Diabetes\n- Rheumatoid arthritis',
                  'Past medical\nhistory:\n1. Diabetes\n2. rheumatoid\narthritis',
                  'PMH: rheumatoid arthritis\nSocial History:\nRetired.',
                  'History of Present Illness: This woman has a history of COPD and rheumatoid arthritis.',
                  'She was diagnosed with rheumatoid arthritis.'):
            with self.subTest(x=x): self.assertEqual(statuses(x),{'strong'})

    def test_family_uncertainty_education(self):
        for x,s in [
            ('Family History:\nMother had rheumatoid arthritis.','family'),
            ('PMH: Father had rheumatoid arthritis.','family'),
            ('Past Medical History: possible rheumatoid arthritis','ambiguous'),
            ('PMH: tested for rheumatoid arthritis','ambiguous'),
            ('PMH: FH of rheumatoid arthritis','family'),
            ('PMH: juvenile rheumatoid arthritis','ambiguous'),
            ('Past medical history: signs of rheumatoid arthritis','ambiguous'),
            ('Social history:\nPatient denies a history of rheumatoid arthritis.','negative'),
            ('PMH: rheumatoid arthritis was ruled out.','negative'),
            ('Discharge instructions: Methotrexate is used in the treatment of rheumatoid arthritis.','other_context'),
            ('PMH: Stable on room air, no complaints.\nAssessment:\nScreen for rheumatoid arthritis.','ambiguous'),
            ('Past history:\nRA','ambiguous'),
            ('PMH: inflammatory arthritis','ambiguous')]:
            with self.subTest(x=x): self.assertEqual(statuses(x),{s})
        self.assertEqual(statuses('PMH:\nSeptic arthritis.\nStable on RA.\nPhysical examination: RA pressure measured.'),set())

    def test_contradiction_and_excerpts(self):
        x='PMH: rheumatoid arthritis\nFamily History:\nMother had rheumatoid arthritis.\nHistory of present illness:\nShe denied any prior rheumatoid arthritis.'
        results=assess_note(x)
        self.assertEqual({i['status'] for i in results},{'strong','family','negative'})
        self.assertTrue(all(set(i)=={'status','reason','excerpt'} for i in results))

if __name__=='__main__':
    unittest.main()
