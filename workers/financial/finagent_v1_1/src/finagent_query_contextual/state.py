"""Source-bound, server-confirmed dialogue slots; never financial answer data."""
from copy import deepcopy
import re
from finagent_query_ai_v2 import core as v2

TARGETS = ('metric','primary_period','comparison_period','comparison_relation','scope','other','none')
PREFIXES = {'metric':'Chỉ tiêu đã xác nhận', 'primary_period':'Kỳ/ngày chính đã xác nhận',
    'comparison_period':'Kỳ/ngày đối chiếu đã xác nhận', 'comparison_relation':'Cách đối chiếu đã xác nhận',
    'scope':'Phạm vi đã xác nhận', 'other':'Lời làm rõ của người dùng'}
RELATIONS = {'same_period_last_year':'So với cùng kỳ năm trước',
    'previous_period':'So với kỳ liền trước','previous_year_end':'So với cuối năm trước',
    'beginning_of_year':'So với đầu năm'}

def natural_value(item):
    value = item.get('value','')
    label = item.get('label')
    if isinstance(label,str) and label.strip() and (value in RELATIONS or re.fullmatch(r'[a-z][a-z0-9_]+',value or '')):
        return label
    if value in RELATIONS:
        return RELATIONS[value]
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}',value or ''):
        year,month,day=value.split('-')
        return f'Tại ngày {day}/{month}/{year}'
    return value

def _legacy_target(item):
    value=item.get('value','')
    if value in RELATIONS:
        return 'comparison_relation'
    return 'other'

def confirmed_slots(history,document_id):
    # Reuse the existing document/confirmation/size validation before reading extras.
    v2._history(history,document_id)
    slots={}
    for item in history:
        if item.get('kind')!='user_clarification':
            continue
        target=item.get('field',item.get('slot_target',_legacy_target(item)))
        if target not in TARGETS or target=='none':
            raise v2.ProposalValidationError('INVALID_CONFIRMED_SLOT_TARGET')
        value=natural_value(item)
        v2._text(value,1500)
        label=item.get('label',value)
        v2._text(label,1500)
        slots[target]={'value':value,'label':label,'origin':item.get('origin','USER_CLARIFICATION'),
                       'status':'USER_CONFIRMED','semantic_answer_verified':False}
    return slots

def project_history(history,document_id):
    """Keep latest explicit role separately, while retaining untargeted free text."""
    confirmed_slots(history,document_id)
    last={}
    for index,item in enumerate(history):
        if item.get('kind')=='user_clarification':
            target=item.get('field',item.get('slot_target',_legacy_target(item)))
            if target not in ('other','none'):
                last[target]=index
    result=[]
    for index,item in enumerate(history):
        value=deepcopy(item)
        if value.get('kind')=='user_clarification':
            target=value.get('field',value.get('slot_target',_legacy_target(value)))
            if target not in ('other','none') and last.get(target)!=index:
                continue
            value.update(field=target,slot_target=target,value=natural_value(value))
            # Roles are sent in server_confirmed_slots, not embedded by editing
            # the user's quoted text. This keeps literal grounding and limits.
        result.append(value)
    return result

def needs_comparison(question,slots):
    from .guard import fold
    text=fold(question)
    return bool('comparison_period' in slots or 'comparison_relation' in slots or
                re.search(r'\b(?:so sanh|so voi|thay doi|chenh lech|tang hay giam|tang giam|hon truoc)\b',text))

def comparison_cancelled(question,history):
    from .guard import fold
    texts=[question]+[h.get('value','') for h in history if h.get('kind')=='user_clarification']
    for value in reversed(texts):
        text=fold(value)
        if re.search(r'\b(?:khong (?:can )?so sanh|bo (?:phan )?so sanh|dung so sanh|khong doi chieu)\b',text):
            return True
        if re.search(r'\bchi (?:lay|xem|can)\b',text) and not re.search(r'\b(?:so sanh|doi chieu|chenh lech|tang giam)\b',text):
            return True
    return False

def target_from_result(result,question,context,history):
    """Use model target unless the independent guard asks a different field."""
    if result['action']=='SEARCH':
        return 'none'
    missing=result.get('missing_fields',[])
    proposed=result.get('clarification_target')
    aliases={'metric':'metric','scope':'scope','period':'primary_period','reference':'comparison_period',
             'basis':'other','other':'other'}
    if proposed in TARGETS and proposed!='none':
        field='period' if proposed in ('primary_period','comparison_period','comparison_relation') else proposed
        if field in missing or (field=='period' and 'reference' in missing):
            return proposed
    slots=confirmed_slots(history,context['document_id'])
    first=next((f for f in ('scope','metric','period','reference','basis','other') if f in missing),'other')
    if first in ('period','reference'):
        if needs_comparison(question,slots):
            if 'primary_period' not in slots:
                return 'primary_period'
            return 'comparison_period'
        return 'primary_period'
    return aliases.get(first,'other')
