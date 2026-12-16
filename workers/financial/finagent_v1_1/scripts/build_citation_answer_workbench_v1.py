"""Copilot review offline chỉ đọc outputs đã khóa, không chấm hoặc gọi model.

Payload chuẩn hóa không chứa Gold. Citation hợp lệ về cấu trúc luôn tách khỏi
đánh giá ý nghĩa đáp án; trang không có nút tự duyệt hoặc tự phát hành.
"""
from copy import deepcopy
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import argparse
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

OWN = Path(__file__).resolve().parents[1]
VERSION = 'CITATION_ANSWER_WORKBENCH_V1'
_HASH = re.compile(r'^[0-9a-f]{64}$')
_FORBIDDEN = {'gold_answer', 'gold_evidence', 'gold_calculation', 'answer_components',
              'trap_note', 'gold_category', 'category', 'expected_answer', 'gold_record',
              'evaluation', 'correctness', 'verdict', 'gold_source_ids', 'gold_context'}
_SECRET = re.compile(r'api[_-]?key|authorization|password|access[_-]?token|refresh[_-]?token|client[_-]?secret', re.I)
_CITATION_FIELDS = {'source_id', 'quote', 'claim_text', 'source_document_id', 'page', 'pdf_page', 'table_id',
                    'row', 'col', 'cell_id', 'block_id', 'grounding', 'locator_precision',
                    'quote_start', 'quote_end', 'canonical_source_unit_ids'}


def require(ok, message):
    if not ok:
        raise ValueError('CITATION_WORKBENCH: ' + message)


def _no_forbidden_fields(value):
    if isinstance(value, dict):
        for key, item in value.items():
            require(key not in _FORBIDDEN and not _SECRET.search(key), 'Gold/secret/evaluation field prohibited: ' + key)
            _no_forbidden_fields(item)
    elif isinstance(value, list):
        for item in value:
            _no_forbidden_fields(item)


class SourceTable(HTMLParser):
    ALLOWED = {'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'br'}
    BLOCKED = {'script', 'style', 'iframe', 'object'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCKED:
            self.skip += 1
        if self.skip:
            return
        if tag in self.ALLOWED:
            kept = []
            for key, value in attrs:
                if key in {'rowspan', 'colspan'} and isinstance(value, str) and value.isascii() and value.isdecimal():
                    number = int(value)
                    if 1 <= number <= 100:
                        kept.append(f' {key}="{number}"')
            self.parts.append('<' + tag + ''.join(kept) + '>')

    def handle_endtag(self, tag):
        if tag in self.BLOCKED and self.skip:
            self.skip -= 1
            return
        if not self.skip and tag in self.ALLOWED and tag != 'br':
            self.parts.append('</' + tag + '>')

    def handle_data(self, value):
        if not self.skip:
            self.parts.append(escape(value))


def source_html(value):
    parser = SourceTable()
    parser.feed(value)
    parser.close()
    return ''.join(parser.parts)


def _pdf_metadata(value, document_id):
    if value is None:
        return None
    require(isinstance(value, dict) and value.get('authorized') is True, 'PDF must be explicitly registered')
    require(value.get('document_id') == document_id and _HASH.fullmatch(value.get('sha256', '')), 'PDF identity/hash metadata')
    href = value.get('href')
    require(isinstance(href, str) and href and '\\' not in href and not any(ord(c) < 32 for c in href), 'local PDF href required')
    parsed = urlsplit(href)
    require(parsed.scheme in ('', 'file') and not parsed.netloc and not parsed.query and not parsed.fragment, 'external/active PDF URL prohibited')
    path = unquote(parsed.path)
    require(path.casefold().endswith('.pdf') and 'fpt' not in path.casefold(), 'only authorized DEV PDF links')
    require(not path.startswith('//') and '\\' not in path, 'network PDF path prohibited')
    return {'document_id': document_id, 'sha256': value['sha256'], 'href': href, 'authorized': True}


def _citation(value, document_id):
    require(isinstance(value, dict), 'citation object required')
    result = {key: deepcopy(item) for key, item in value.items() if key in _CITATION_FIELDS}
    require(isinstance(result.get('source_id'), str) and isinstance(result.get('quote'), str), 'citation source/quote strings')
    if result.get('source_document_id') is not None:
        require(result['source_document_id'] == document_id, 'cross-document citation locator prohibited')
    return result


def _answer(value, document_id):
    require(isinstance(value, dict), 'answer object required')
    parsed = value.get('parsed_response') or {}
    if not parsed and isinstance(value.get('citation_validation'), dict):
        parsed = value['citation_validation'].get('parsed_response') or {}
    require(isinstance(parsed, dict), 'parsed answer object required')
    status = value.get('status', parsed.get('status', 'UNKNOWN'))
    text = value.get('answer_text', parsed.get('answer_text', ''))
    require(isinstance(status, str) and isinstance(text, str), 'answer/status strings required')
    raw = value.get('citations', parsed.get('citations', []))
    require(isinstance(raw, list), 'citations list required')
    result = {'status': status, 'answer_text': text, 'citations': [_citation(c, document_id) for c in raw]}
    for key in ('error_type', 'error_message', 'model', 'requested_model', 'actual_model', 'latency_ms'):
        if key in value:
            result[key] = deepcopy(value[key])
    validation = value.get('citation_validation')
    if validation is not None:
        require(isinstance(validation, dict), 'citation validation object required')
        resolved = validation.get('resolved_citations', [])
        require(isinstance(resolved, list), 'resolved citations list required')
        result['citation_validation'] = {
            'valid': validation.get('valid'), 'status': validation.get('status', 'NOT_VALIDATED'),
            'errors': deepcopy(validation.get('errors', [])),
            'resolved_citations': [_citation(c, document_id) for c in resolved],
            'semantic_answer_verified': False, 'human_review_required': True,
            'automatic_release_authorized': False,
        }
    return result


def normalize_payload(data, *, expected_qa_count=150):
    require(isinstance(data, dict) and data.get('schema_version') == VERSION, 'schema version')
    _no_forbidden_fields(data)
    arms = data.get('arms')
    require(isinstance(arms, list) and len(arms) == len(set(arms)) == 2 and all(isinstance(a, str) for a in arms), 'exactly two arms')
    lock = data.get('prediction_lock', {})
    require(lock.get('PREDICTIONS_LOCKED') is True and _HASH.fullmatch(lock.get('sha256', '')), 'real joint prediction lock metadata required')
    datasets = data.get('datasets')
    require(isinstance(datasets, dict) and datasets, 'datasets required')
    result = {'schema_version': VERSION, 'arms': list(arms), 'prediction_lock': deepcopy(lock), 'datasets': {}}
    count, global_ids = 0, set()
    for name, dataset in datasets.items():
        require(isinstance(dataset, dict) and isinstance(dataset.get('source_document_id'), str), 'document identity')
        document_id = dataset['source_document_id']
        out = {'source_document_id': document_id, 'pdf': _pdf_metadata(dataset.get('pdf'), document_id), 'rows': []}
        rows = dataset.get('rows')
        require(isinstance(rows, list) and rows, 'question rows required')
        if expected_qa_count == 150:
            require(len(datasets) == 3 and len(rows) == 50, 'three documents with exactly50 questions')
        for row in rows:
            require(isinstance(row, dict) and isinstance(row.get('qa_id'), str) and isinstance(row.get('question'), str), 'question identity/text')
            require(row['qa_id'] not in global_ids, 'duplicate question identity')
            global_ids.add(row['qa_id'])
            hits = row.get('hits')
            require(isinstance(hits, list) and len(hits) == 5, 'exactly five raw hits')
            require([h.get('rank') for h in hits] == [1, 2, 3, 4, 5] and len({h.get('chunk_id') for h in hits}) == 5, 'Top5 rank/identity')
            clean_hits = []
            for hit in hits:
                require(isinstance(hit.get('content'), str) and type(hit.get('page')) is int and hit['page'] >= 1, 'canonical hit content/page')
                if hit.get('source_document_id') is not None:
                    require(hit['source_document_id'] == document_id, 'cross-document hit prohibited')
                clean = {k: deepcopy(v) for k, v in hit.items() if k in {'rank', 'chunk_id', 'page', 'source_type', 'content', 'table_id', 'block_id'}}
                clean['safe_html'] = source_html(hit['content'])
                clean_hits.append(clean)
            context = row.get('context', [])
            require(isinstance(context, list), 'context list required')
            clean_context = []
            for source in context:
                require(isinstance(source, dict) and isinstance(source.get('source_unit_id', source.get('source_id')), str)
                        and isinstance(source.get('quote'), str), 'context identity/quote required')
                if source.get('source_document_id') is not None:
                    require(source['source_document_id'] == document_id, 'cross-document context prohibited')
                clean_context.append({k: deepcopy(v) for k, v in source.items() if k in {'source_unit_id', 'source_id', 'quote', 'page', 'block_id', 'grounding'}})
            answers = row.get('answers')
            require(isinstance(answers, dict) and set(answers) == set(arms), 'both answer arms required')
            out['rows'].append({'qa_id': row['qa_id'], 'question': row['question'], 'hits': clean_hits,
                'context': clean_context, 'answers': {arm: _answer(answers[arm], document_id) for arm in arms}})
            count += 1
        result['datasets'][name] = out
    require(count == lock.get('qa_count') and count * 2 == lock.get('arm_records'), 'lock record count differs')
    if expected_qa_count is not None:
        require(count == expected_qa_count, 'expected QA count differs')
    return result


PAGE = r'''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'"><title>FinAgent · câu trả lời và nguồn</title><style>
*{box-sizing:border-box}body{margin:0;font:15px system-ui;color:#203248;background:#f2f5f8}header{padding:22px 25px;background:#142d46;color:white}h1{font-size:23px;margin:0 0 7px}header p{margin:0;color:#cbddea}.toolbar{position:sticky;top:0;z-index:5;display:flex;gap:8px;padding:12px;background:white;border-bottom:1px solid #c6d4df}input,select,button{font:inherit;padding:9px;border:1px solid #b6c8d5;border-radius:6px}input{flex:1;min-width:170px}button{cursor:pointer}main{max-width:1750px;padding:20px;margin:auto}.notice{padding:13px 16px;background:#fff4d9;border:1px solid #e9d39b;border-radius:7px;line-height:1.6}.cols{display:grid;grid-template-columns:1fr 1fr;gap:18px}.card,.panel{background:white;border:1px solid #cad9e5;border-radius:8px;padding:16px;margin:12px 0;min-width:0}h2{font-size:20px;line-height:1.6}h3{font-size:17px;margin:0 0 12px}.answer{white-space:pre-wrap;font-size:16px;line-height:1.65;overflow-wrap:anywhere}.meta{font-size:13px;color:#4d667d;line-height:1.6}.badge{display:inline-block;padding:5px 9px;border-radius:5px;background:#e7eef5;font-size:13px;margin:3px 5px 8px 0}.good{background:#dff2e6;color:#215538}.bad{background:#ffe4e0;color:#87372b}.pending{background:#fff0d2;color:#74591e}.citation{padding:12px;border-left:4px solid #779bbb;background:#f1f6fa;margin:12px 0}.quote{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.6;margin:8px 0}.source{overflow:auto;max-height:460px}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #c4d4e2;padding:7px;vertical-align:top}th{background:#e9f1f7}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px ui-monospace,monospace;line-height:1.5}summary{cursor:pointer;font-weight:600}.context{padding:10px;background:#f0f5f9;margin:9px 0}a{color:#185d94}#identity{font-size:13px;color:#526d85}.empty{padding:18px;color:#667d90}.small{font-size:12px;color:#5d7489}@media(max-width:850px){.cols{grid-template-columns:1fr}.toolbar{flex-wrap:wrap}}
</style><header><h1>FinAgent · câu trả lời và nguồn kiểm chứng</h1><p>Copilot review nội bộ · chỉ đọc outputs đã khóa · cần người kiểm trước khi sử dụng</p></header><div class="toolbar"><select id="dataset" aria-label="Tài liệu"></select><input id="filter" placeholder="Tìm ID hoặc câu hỏi" aria-label="Tìm câu hỏi"><select id="state" aria-label="Trạng thái"><option value="">Tất cả trạng thái</option><option value="ERROR">Có lỗi API/JSON</option><option value="ABSTAIN">Có từ chối</option><option value="INVALID">Có citation không hợp lệ</option></select><select id="qa" aria-label="Câu hỏi"></select><button id="prev" aria-label="Câu trước">←</button><button id="next" aria-label="Câu sau">→</button></div><main><p class="notice">Đây là câu trả lời dự thảo. <b>Citation hợp lệ về ID/quote chưa chứng minh câu trả lời đúng về chỉ tiêu, kỳ, đơn vị hoặc phạm vi.</b> Trang không tự duyệt, sửa đáp án, tính lại số hoặc gọi model. Các bảng/đoạn dưới đây là input thực tế; context cùng trang chưa tự chứng minh thuộc mọi bảng.</p><h2 id="question"></h2><p id="identity"></p><div class="cols"><section id="arm0"></section><section id="arm1"></section></div><details class="panel" open><summary>Nguồn LLM đã nhận · Top5 và context</summary><div class="cols"><section><h3>Top5 canonical nguyên bản</h3><div id="hits"></div></section><section><h3>Context nguồn đã cung cấp</h3><div id="context"></div></section></div></details><details class="panel"><summary>Thông tin khóa và giới hạn</summary><pre id="lock"></pre></details></main><script id="payload" type="application/json">__PAYLOAD__</script><script>
'use strict';const D=JSON.parse(document.getElementById('payload').textContent),$=id=>document.getElementById(id);let current=[];
function node(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;}function opts(e,items){e.replaceChildren();for(const [v,t]of items){const o=node('option',t);o.value=v;e.append(o);}}
opts($('dataset'),Object.keys(D.datasets).map(k=>[k,k]));$('lock').textContent=JSON.stringify({prediction_lock:D.prediction_lock,read_only:true,semantic_answer_verified:false,human_review_required:true,automatic_release_authorized:false},null,2);
function error(a){return Boolean(a.error_type)||/ERROR|FAIL|INVALID_JSON/.test(a.status);}function abstain(a){return /ABSTAIN|REFUS/.test(a.status);}function list(){const q=$('filter').value.toLocaleLowerCase('vi'),state=$('state').value;current=D.datasets[$('dataset').value].rows.filter(r=>(r.qa_id+' '+r.question).toLocaleLowerCase('vi').includes(q)&&(!state||Object.values(r.answers).some(a=>state==='ERROR'?error(a):state==='ABSTAIN'?abstain(a):a.citation_validation&&a.citation_validation.valid===false)));opts($('qa'),current.map((r,i)=>[String(i),r.qa_id]));show();}
function pdfLink(parent,pdf,page){if(pdf&&Number.isInteger(page)&&page>0){const a=node('a','Mở PDF · trang '+page);a.href=pdf.href+'#page='+page;a.target='_blank';a.rel='noopener noreferrer';parent.append(a);}}
function citation(parent,c,pdf){const box=node('div',undefined,'citation');box.append(node('b',c.source_id));if(c.claim_text)box.append(node('div','Phát biểu: '+c.claim_text,'quote'));box.append(node('div','Trích nguồn: '+c.quote,'quote'));const coords=['Trang '+(c.pdf_page||c.page||'chưa resolve')];for(const key of ['table_id','row','col','cell_id','block_id'])if(c[key]!==undefined&&c[key]!==null)coords.push(key+': '+c[key]);box.append(node('div',coords.join(' · '),'meta'));pdfLink(box,pdf,c.pdf_page||c.page);const details=node('details');details.append(node('summary','Locator và grounding nguyên bản'),node('pre',JSON.stringify(c,null,2)));box.append(details);parent.append(box);}
function show(){const r=current[Number($('qa').value)],doc=D.datasets[$('dataset').value];for(const id of ['arm0','arm1','hits','context'])$(id).replaceChildren();$('question').textContent=r?r.question:'Không có câu phù hợp';$('identity').textContent=r?r.qa_id+' · '+$('dataset').value+' · '+doc.source_document_id:'';if(!r)return;
D.arms.forEach((arm,i)=>{const a=r.answers[arm],panel=node('article',undefined,'card');panel.append(node('h3',arm),node('span',a.status,'badge '+(error(a)?'bad':abstain(a)?'pending':'')),node('span','Ngữ nghĩa: chờ người kiểm','badge pending'));panel.append(node('div',a.answer_text||'Chưa có answer_text.','answer'));if(a.error_type||a.error_message)panel.append(node('pre',(a.error_type||'')+'\n'+(a.error_message||'')));const model=a.actual_model||a.model||a.requested_model;if(model)panel.append(node('p','Model: '+(typeof model==='string'?model:JSON.stringify(model)),'meta'));
const v=a.citation_validation;if(v){const refusal=v.status==='VALID_ABSTENTION';panel.append(node('span',refusal?'Từ chối đúng schema · không phát citation':v.valid===true?'Citation ID/quote hợp lệ':v.valid===false?'Citation không hợp lệ':'Citation chưa được kiểm','badge '+(refusal?'pending':v.valid===true?'good':v.valid===false?'bad':'pending')));if(v.errors&&v.errors.length)panel.append(node('pre',JSON.stringify(v.errors,null,2)));for(const c of v.resolved_citations||[])citation(panel,c,doc.pdf);}else panel.append(node('p','Nhánh này chưa có kiểm citation.','meta'));if(a.citations.length){const raw=node('details');raw.append(node('summary','Citations model trả nguyên bản'),node('pre',JSON.stringify(a.citations,null,2)));panel.append(raw);}$( 'arm'+i).append(panel);});
for(const h of r.hits){const box=node('article',undefined,'card');box.append(node('b','#'+h.rank+' · '+h.chunk_id+' · Trang '+h.page));pdfLink(box,doc.pdf,h.page);const view=node('div',undefined,'source');view.innerHTML=h.safe_html;box.append(view);const raw=node('details');raw.append(node('summary','Canonical C1 nguyên văn'),node('pre',h.content));box.append(raw);$('hits').append(box);}if(!r.context.length)$('context').append(node('p','Không có context bổ sung.','empty'));for(const s of r.context){const box=node('div',undefined,'context');box.append(node('b',(s.source_unit_id||s.source_id)+' · Trang '+(s.page||'?')),node('div',s.quote,'quote'));pdfLink(box,doc.pdf,s.page);$('context').append(box);}}
for(const id of ['dataset','state'])$(id).addEventListener('change',list);$('filter').addEventListener('input',list);$('qa').addEventListener('change',show);for(const [id,d]of [['prev',-1],['next',1]])$(id).addEventListener('click',()=>{if(current.length){$('qa').value=String((Number($('qa').value)+d+current.length)%current.length);show();}});list();
</script></html>'''


def encode_payload(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')


def build(data, output, *, expected_qa_count=150):
    output = Path(output).resolve()
    require(not output.exists() and output.parent == OWN/'runs' and output.name.startswith('citation_answer_workbench_'), 'append-only output boundary')
    cleaned = normalize_payload(data, expected_qa_count=expected_qa_count)
    output.mkdir()
    with (output/'index.html').open('x', encoding='utf8') as f:
        f.write(PAGE.replace('__PAYLOAD__', encode_payload(cleaned)))
    manifest = {'status': 'OFFLINE_LOCKED_CITATION_ANSWER_REVIEW_NOT_PRODUCTION',
        'schema_version': VERSION, 'qa_count': cleaned['prediction_lock']['qa_count'],
        'arm_records': cleaned['prediction_lock']['arm_records'], 'prediction_lock_sha256': cleaned['prediction_lock']['sha256'],
        'normalized_payload_sha256': sha256(encode_payload(cleaned).encode('utf8')).hexdigest(),
        'html_sha256': sha256((output/'index.html').read_bytes()).hexdigest(), 'source_html_sanitized': True,
        'Gold_content_reads': 0, 'new_model_API_calls': 0, 'semantic_answer_verified': False,
        'human_review_required': True, 'automatic_release_authorized': False, 'service_promoted': False,
        'pdf_link_scope': 'EXPLICIT_CALLER_REGISTERED_LOCAL_DEV_DOCUMENTS_ONLY'}
    with (output/'manifest.json').open('x', encoding='utf8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    return {'workbench': str(output/'index.html'), 'qa_count': manifest['qa_count'], 'arm_records': manifest['arm_records']}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--payload', required=True)
    p.add_argument('--payload-sha256', required=True)
    p.add_argument('--prediction-lock', required=True)
    p.add_argument('--output', required=True)
    a = p.parse_args()
    blob = Path(a.payload).read_bytes()
    require(sha256(blob).hexdigest() == a.payload_sha256, 'payload hash drift')
    data = json.loads(blob)
    lock_blob = Path(a.prediction_lock).read_bytes()
    lock = json.loads(lock_blob)
    require(lock.get('PREDICTIONS_LOCKED') is True, 'real prediction lock missing')
    require(sha256(lock_blob).hexdigest() == data.get('prediction_lock', {}).get('sha256'), 'prediction lock hash differs')
    require(lock.get('qa_count') == data['prediction_lock']['qa_count'] and lock.get('arm_records') == data['prediction_lock']['arm_records'], 'prediction lock matrix differs')
    print(build(data, a.output))


if __name__ == '__main__':
    main()
