"""Conservative chart-evidence triage. Apply locally to pre-index notes only.

assess_note(text) returns candidate evidence, never a clinical diagnosis. An
excerpt can contain controlled record text and must remain on the study host.
The positive class requires the full disease name in the patient's past history
or in an explicit, established patient-history assertion. Acronyms alone cannot
support a positive or a negative determination.
"""
import re

DISEASE = re.compile(r"\brheumatoid[\s-]+arthritis\b", re.I)
ABBR = re.compile(r"\bRA\b")
INFLAMMATORY = re.compile(r"\b(?:inflammatory (?:poly)?arthritis|polyarthritis|arthritis)\b",re.I)
OTHER_ARTHRITIS = re.compile(r"\b(?:osteo|degenerative|septic|infectious|psoriatic|reactive|gouty|crystal|juvenile|traumatic|viral|bacterial|lyme|gonococcal)[ -]?$",re.I)
PMH_TITLE = r"(?:past medical(?: (?:and|&) surgical)? history|past medical/surgical history|medical history|past history|PMHx?|PM/SH)"
FH_TITLE = r"(?:family(?: medical)? (?:history|hx)|FHx?|family history/social history)"
EDU_TITLE = r"(?:patient education|discharge instructions|patient instructions|follow[ -]?up instructions|recommendations for patients)"
OTHER_TITLE = (r"(?:history of present illness|HPI|chief complaint|discharge diagnosis|discharge diagnoses|"
               r"admission diagnos[ei]s|brief hospital course|hospital course|allergies|medications(?: on admission)?|"
               r"discharge medications|social history|physical exam(?:ination)?|assessment(?: and plan)?|"
               r"review of systems|pertinent results|surgical history|past surgical history|discharge condition)")
HEADERS = [('family', FH_TITLE), ('education', EDU_TITLE), ('pmh', PMH_TITLE), ('other', OTHER_TITLE)]
HEADERS = [(key, re.compile(r"^\s*"+expr+r"\s*(?::\s*(.*)|[.:]?\s*$)", re.I)) for key,expr in HEADERS]
SUBHEAD = re.compile(r"^(?:[A-Za-z][A-Za-z /&()_-]{1,45}):\s*$")
FAMILY = re.compile(r"\b(?:family|familial history|parents?|mother|father|maternal|paternal|sisters?|brothers?|siblings?|daughter|son|aunts?|uncles?|grand(?:mother|father|parent)|spouse|husband|wife|niece|nephew|FHx?)\b", re.I)
GENERIC = re.compile(r"\b(?:if (?:you|one|the patient)|for example|e\.g\.|can occur|can be seen|patients (?:who|with)|people (?:who|with)|individuals with|used to treat|used in the treatment of|indications? for|educational|handout|risk (?:factor|of developing)|should be (?:assessed|screened) for)\b", re.I)
POSSIBLE = re.compile(r"(?:\?|\b(?:possible|possibility|possibly|probable|perhaps|suspect(?:s|ed)?|suspicion|query|question(?:able)?|unclear|uncertain|unconfirmed|unlikely|differential|evaluate for|evaluation for|screen(?:ing)? for|test(?:ing|ed)? for|assessment of possible|assess for|investigat(?:e|ion) for|work[ -]?up (?:for|of)|concern(?:ing)? for|concerned (?:for|about)|rule[ds]? out|r/o|versus|vs\.?(?=\s|$)|cannot (?:exclude|rule out)|mimic(?:s|king)?|misdiagnos(?:is|ed)|initially thought|thought to|never confirm(?:ed)?|whether|consider(?:ing)?)\b)",re.I)
DENIAL = re.compile(r"\b(?:denies?|denied|denying|no|not|without|negative for|never had|does not have|did not have|no longer (?:felt|thought) to have|ruled out)\b",re.I)
EXPLICIT_NEGATIVE = re.compile(r"\b(?:denies?|denied|denying|without|no|negative for|never had|never diagnosed with|does not have|did not have)\s+(?:(?:any|a|known|personal|past|prior|medical|history|diagnosis|hx|of|evidence|for|of)\s+){0,6}$",re.I)
# These alternative uses are only suppressed for the bare upper-case acronym.
NON_DISEASE_ABBR = re.compile(r"(?:\b(?:on|to|weaned to|satting on|saturating on|off O2 on)\s+(?:\d+%\s+)?RA\b|"
                            r"\bRA\s+(?:pressure|saturation|sat\b|lead|enlargement|appendage|catheter|air|systolic)|"
                            r"\b(?:room air|right atri(?:um|al)|pulmonary artery|SpO2|o2 sat|oxygen saturation)\b)",re.I)
HISTORY = re.compile(r"\b(?:personal (?:medical )?history of|medical history (?:of|includes|notable for|significant for)|"
                     r"(?:a |the |past |prior )?history (?:notable |significant )?(?:of|for)|hx of|h/o|PMH(?:x)? (?:of|includes|significant for|notable for)|"
                     r"(?:patient|pt|he|she) (?:has|had|has had|suffers from|was diagnosed with)|"
                     r"(?:woman|man|female|male) (?:with|w/))\s+(?!suspect)",re.I)
HISTORY_DIRECT = re.compile(r"\b(?:established|known|longstanding|long-standing|chronic|prior diagnosis of|diagnosed with)\s+(?:(?:seropositive|seronegative|erosive|severe)\s+)*$",re.I)
ESTABLISHED_AFTER = re.compile(r"^\s*(?:\([^)]{0,24}\)\s*)?(?:was diagnosed in|diagnosed in|since (?:age|childhood|[0-9]{4}))\b",re.I)
MENTION_SELF = re.compile(r"\b(?:her|his|patient['’]s)\s+$",re.I)
ABBR_HINT = re.compile(r"\b(?:rheumatolog\w*|seropositive|seronegative|methotrexate|DMARDs?|abatacept|etanercept|adalimumab|infliximab|leflunomide|PMHx?|history of|hx of|h/o)\b",re.I)
LIST = re.compile(r"^\s*(?:[-*•#]|\d+[.)])\s*")
# Full stops followed by uppercase or a line break after a complete sentence
# separate unrelated statements; do not split at disease-name line wrapping.
BOUNDARY = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9•#])")

def _blocks(text):
    text = str(text or '').replace('\r\n','\n').replace('\r','\n')
    text = re.sub(r"(?im)^(past medical|family medical|family)\s*\n\s*(history\s*:)",r"\1 \2",text)
    section='other'
    buf=[]
    def flushed():
        result=' '.join(buf)
        buf.clear()
        return result
    for line in text.splitlines():
        line=line.strip()
        if not line:
            if buf:
                yield section,flushed()
            continue
        header=None
        for key,rx in HEADERS:
            m=rx.match(line)
            if m:
                header=(key,(m.group(1) or '').strip())
                break
        if header is None and SUBHEAD.fullmatch(line):
            header=('other','')
        if header:
            if buf:
                yield section,flushed()
            section,line=header
        if not line:
            continue
        if buf and (LIST.match(line) or buf[-1].endswith(('.', '!', '?'))):
            yield section,flushed()
        buf.append(line)
    if buf:
        yield section,flushed()

def _near(fragment,found):
    """Keep modest context for display and limit tagging spillover on lists."""
    a,b=found.span()
    return fragment[max(0,a-125):min(len(fragment),b+125)].strip()

def _classify(section,fragment,m):
    prefix=fragment[:m.start()]
    suffix=fragment[m.end():]
    ctx=_near(fragment,m)
    named=bool(DISEASE.fullmatch(m.group()))
    if not named and NON_DISEASE_ABBR.search(ctx):
        return None
    if section=='family' or FAMILY.search(ctx):
        return ('family','relative_or_family_context')
    if section=='education' or GENERIC.search(ctx):
        return ('other_context','general_information_or_instructions')
    if not named and not ABBR.fullmatch(m.group()):
        if section=='pmh' and not OTHER_ARTHRITIS.search(prefix[-28:]) and not re.match(r"^\s*(?:due to|secondary to|following)\b",suffix,re.I):
            return ('ambiguous','nonspecific_arthritis_in_personal_history')
        return None
    if not named:
        if section=='pmh' or ABBR_HINT.search(ctx):
            return ('ambiguous','unexpanded_RA_in_history_or_rheumatology_context')
        return None
    if EXPLICIT_NEGATIVE.search(prefix[-95:]) or re.match(r"^\s+(?:was |has been |is )?ruled out\b",suffix,re.I):
        return ('negative','explicit_negation_of_named_disease')
    if POSSIBLE.search(ctx) or DENIAL.search(ctx):
        return ('ambiguous','uncertain_diagnosis_or_negation_in_context')
    if re.search(r"\b(?:juvenile(?: idiopathic)?|childhood[- ]onset juvenile)\s+$",prefix[-40:],re.I):
        return ('ambiguous','juvenile_arthritis_subtype_requires_review')
    if re.search(r"\b(?:risk|signs?|symptoms?|markers?|features?|test|tests|testing|criteria|serolog(?:y|ies)|antibod(?:y|ies))\s+(?:for|of)\s*$",prefix[-60:],re.I):
        return ('ambiguous','manifestation_or_workup_without_established_history')
    if section=='pmh':
        return ('strong','named_disease_in_personal_medical_history')
    if HISTORY.search(prefix[-100:]) or HISTORY_DIRECT.search(prefix[-60:]) or (MENTION_SELF.search(prefix[-45:]) and ESTABLISHED_AFTER.search(suffix)):
        return ('strong','explicit_established_patient_history')
    return ('ambiguous','named_disease_without_established_personal_history')

def assess_note(text):
    out=[]
    seen=set()
    for section,block in _blocks(text):
        for fragment in BOUNDARY.split(block):
            named=list(DISEASE.finditer(fragment))
            hits=named or list(ABBR.finditer(fragment))
            if not hits and section=='pmh':
                hits=list(INFLAMMATORY.finditer(fragment))
            for m in hits:
                tag=_classify(section,fragment,m)
                if not tag:
                    continue
                status,reason=tag
                excerpt=_near(fragment,m)
                key=(status,reason,excerpt)
                if key not in seen:
                    seen.add(key)
                    out.append(dict(status=status,reason=reason,excerpt=excerpt))
    return out
