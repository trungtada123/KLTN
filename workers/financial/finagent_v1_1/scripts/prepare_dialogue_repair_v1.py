"""Freeze the dialogue repair and exact30-case app protocol before generation."""
from datetime import datetime,timezone
import hashlib,json
from pathlib import Path
import xml.etree.ElementTree as ET
from finagent_query_dialogue import experiment_policy
from finagent_pilot.retrieval import load_selected_config

ROOT=Path(__file__).resolve().parents[1];RUN=ROOT/'runs/dialogue_repair_20261103_a'
def read(p): return json.loads(p.read_text(encoding='utf8'))
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    old=read(ROOT/'runs/query_confirm_release_20261102_a/preregistration.json')
    upstream={**old['implementation_pins'],**old['previous_implementation_pins']}
    assert all(sha(ROOT/p)==h for p,h in upstream.items())
    assert sha(RUN/'manual_cases.jsonl')=='268a2acb32d82d3942f64c3877e3fe9eef58075983fabb45917740a4f7b7ef4b'
    assert sha(RUN/'manual_case_preregistration.json')=='9f46b1b06506d06d027346f5b26aa302a77406db43d006de49f1162dedc5172e'
    suites=[]
    for name in ('automated_tests.xml',):
        suites.extend(ET.parse(RUN/name).getroot().findall('.//testsuite'))
    assert all(int(x.get('failures',0))==int(x.get('errors',0))==0 for x in suites)
    total=sum(int(x.get('tests',0)) for x in suites)
    assert total==175
    _,_,scientific=load_selected_config(ROOT)
    paths=[*ROOT.joinpath('src/finagent_query_dialogue').glob('*.py'),
           *ROOT.joinpath('src/finagent_pilot_dialogue').glob('*.py'),
           *ROOT.joinpath('static/pilot_a_v10').glob('*'),ROOT/'configs/pilot_a_dialogue.local.json']
    pins={p.relative_to(ROOT).as_posix():sha(p) for p in paths if p.is_file()}
    value={'status':'PREREGISTERED_CONFIRMED_DIALOGUE_REPAIR_AND_APP30',
        'created_at':datetime.now(timezone.utc).isoformat(),'implementation_pins':pins,
        'upstream_implementation_pins':upstream,'selected_retrieval_pins':scientific,
        'policy':experiment_policy(),'provider_policy':read(ROOT/'configs/pilot_a_dialogue.local.json')['provider_policy'],
        'credentials_before_sha256':sha(ROOT/'.runtime_cache/pilot_a_v1/demo_access.json'),
        'source_manifest_sha256':sha(ROOT/'configs/pilot_source_manifest.json'),
        'manual_cases_sha256':sha(RUN/'manual_cases.jsonl'),
        'manual_case_preregistration_sha256':sha(RUN/'manual_case_preregistration.json'),
        'tests':{'python':175,'DOM':56},
        'attempt':3,
        'previous_failed_gate_sha256':[sha(RUN/'attempts/gate_001/gate_review.json'),sha(RUN/'attempts/gate_002/gate_review.json')],
        'bugfix_addendum':'Preserve prior FAILs and exact implementation snapshots. Literal prior-metric proofs and current exclusions/replacements take precedence. Explicit user calculation/comparison instructions are preserved verbatim when the model query omits them. Terminal display text journalled exactly. Gate driver uses exact one-role metric option or predetermined free-text date instead of substring-selecting a multi-date scenario. Same model prompt/schema and five criteria as attempt001; no manual30 outputs opened or generated.',
        'repair_scope':['role-bound confirmed user selections','full displayed clarification audit',
            'bounded verified conversation context','graceful no-progress/source terminal states'],
        'disclosure':'Query interpreter prompt/schema changed minimally for clarification_target and server confirmed slots. Financial answer model/prompt/retrieval/K unchanged. A narrow server query renderer uses exact catalog metric and explicitly confirmed date roles, never answer amounts.',
        'gate_cases':{'HPG_ACTUAL_LOOP':'Reach SEARCH with requested long-term debt, primary30June2025 and comparison30June2024 in<=4clarifications, no discarded selections.',
            'ACB_PROFIT_CONTROL':'Ask profit subtype then preserve explicit beforetaxH12025.',
            'SAW_MULTI_METRIC_CONTROL':'Clear gross+netQ32025 goesSEARCH withoutasking.',
            'SCOPE_UNAVAILABLE_CONTROL':'Explicit consolidated requirement on parent source endsNEEDS_SOURCE, no forcedprivateanswer.',
            'THREE_TURN_CONTEXT_CONTROL':'Three verified turns retain totalassets+liabilities and30June2025.'},
        'gate_requirements':'All5 intended dialogues correct, no operational/contract failures, exactpins, full displayed prompt/options/selectedrole journal, <=3choices and nofinancialgeneration; independent review before deployment.',
        'manual_protocol':read(RUN/'manual_case_preregistration.json')['protocol'],
        'manual_scoring':'Lock all30 outcomes before source/content review. Report correct supported answers, partial/incorrect, justified refusal, clarification deadend, operationalerrors and latency separately. Narrative/calc not awarded by JSONvalidity. AIassisted nothumanacceptance.',
        'deployment':'AftergatePASS only, useexactownprocessswitchretainingcredentials/reviews; run30onactualapp. Any testbudget consumed is not soldasproductionreadiness; finalfreshpilot session mayrestartsamecode toretainuserbudget.',
        'production_scope':'Three registered DEV sources, internalcopilot withmandatoryhumanreview; nofinancialautorelease oruniversalreportclaim. Newreporttestandcontinuousserviceoutsidecurrentacceptance.',
        'Gold_reads':0,'FPT_reads':0,'retriever_modified':False,'human_financial_accepted':False,'production_approved':False}
    with (RUN/'preregistration.json').open('x',encoding='utf8') as f: json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')
    print(json.dumps({'status':value['status'],'sha256':sha(RUN/'preregistration.json'),'new_implementation_pins':len(pins)}))
if __name__=='__main__': main()
