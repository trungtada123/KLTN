"""Self-contained review dashboard joining locked decisions and verdicts."""
import html,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];RUN=ROOT/'runs/dialogue_repair_20261103_a'
def read(p):return json.loads(p.read_text(encoding='utf8'))
def esc(v):return html.escape(str(v or ''),quote=True)
def main():
    summary=read(RUN/'manual_review_summary.json')
    reviews={r['case_id']:r for r in summary['records']}
    labels={'CORRECT_SUPPORTED':'Đúng và đủ nguồn','PARTIAL':'Đúng một phần / chưa đầy đủ','INCORRECT':'Sai nội dung/phạm vi',
        'JUSTIFIED_REFUSAL':'Từ chối hợp lý','UNVERIFIED_REFUSAL':'Từ chối dù tài liệu có thể trả lời',
        'NOT_ANSWERED_CLARIFY':'Dừng ở hỏi lại','OPERATIONAL_ERROR':'Lỗi vận hành','NOT_RUN':'Chưa chạy do lượt trước chưa xác nhận'}
    cards=[]
    for doc in ('sawaco_dev','acb_dev2','hpg_dev3'):
        for case in read(RUN/('review_input_'+doc+'.json')):
            review=reviews[case['case_id']];by_turn={x['turn']:x for x in review['turn_reviews']};parts=[]
            for turn in case['turns']:
                verdict=by_turn[turn['turn']]
                parts.append('<h3>Lượt '+str(turn['turn'])+' · '+esc(labels[verdict['answer_verdict']])+'</h3><p class="query">'+esc(turn['question'])+'</p>')
                for stage in turn['stages']:
                    decision=stage['decision'];parts.append('<p><small>'+esc(stage['stage'])+' · '+esc(decision.get('action'))+'</small></p>')
                    if decision.get('prompt'):parts.append('<p><b>Hỏi lại / thông báo:</b> '+esc(decision['prompt'])+'</p>')
                    if decision.get('options'):parts.append('<ul>'+''.join('<li>'+esc(x['label'])+'</li>' for x in decision['options'])+'</ul>')
                    if decision.get('resolved_question'):parts.append('<p><b>Query tìm kiếm:</b> '+esc(decision['resolved_question'])+'</p>')
                parts.append('<p class="answer"><b>Đáp án đã lưu:</b> '+esc(turn.get('answer_text') or turn.get('answer_status') or 'Không có đáp án tài chính')+'</p>')
                parts.append('<p><b>Review:</b> '+esc(verdict['reason'])+'</p>')
                if verdict.get('calculation_check'):parts.append('<p><b>Kiểm phép tính:</b> '+esc(verdict['calculation_check'])+'</p>')
                image=RUN/'source_pages'/f"{case['case_id']}_turn{turn['turn']}.png"
                if image.exists():parts.append('<p><a target="_blank" rel="noopener" href="source_pages/'+esc(image.name)+'">Mở trang PDF nguồn đã tải từ app</a></p>')
                parts.append('<details><summary>Citation và nguồn thực tế</summary>'+''.join('<blockquote>'+esc(x['citation'].get('quote'))+'<br><small>'+esc(x['citation']['source_id'])+' · PDF '+esc(x['citation'].get('pdf_page'))+'</small></blockquote>' for x in turn['citation_sources'])+'</details>')
            cards.append('<article data-doc="'+esc(doc)+'" data-verdict="'+esc(review['case_verdict'])+'"><h2>'+esc(case['case_id'])+' · '+esc(doc)+' · '+esc(review['case_verdict'])+'</h2>'+''.join(parts)+'</article>')
    counts=''.join('<tr><td>'+esc(labels[k])+'</td><td>'+str(v)+'</td></tr>' for k,v in summary['answer_verdict_counts'].items())
    body='''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Review 30 ca ứng dụng V10</title><style>body{font:16px/1.6 system-ui;background:#eef3f9;color:#17304f;max-width:1100px;margin:auto;padding:24px}article,header{background:white;border:1px solid #cbd8e7;border-radius:12px;padding:22px;margin:18px 0}.query{font-weight:650}.answer{background:#f2f7fd;padding:14px;white-space:pre-wrap}blockquote{margin:8px 0;padding:8px;border-left:3px solid #286aaa;overflow-wrap:anywhere}td{padding:5px 14px;border-bottom:1px solid #dce5ef}button,select,input{font:inherit;padding:8px}a{color:#165fa5}article[hidden]{display:none}</style><header><h1>30 ca / 36 lượt câu hỏi — ứng dụng V10</h1><p>Review AI hỗ trợ sau khóa, chưa phải human nghiệm thu. Không chạy lại chọn lọc. 17/30 ca hoàn tất đúng toàn bộ hành vi/đáp án; từng lượt có bảng phân loại riêng. Từ chối hợp lý không phải đáp án số đúng; hỏi lại không bị gộp thành sai số.</p><table>'''+counts+'''</table><p><a href="manual_predictions_lock.json">Khóa kết quả</a> · <a href="manual_review_summary.json">Review JSON</a> · <a href="index.html">Chi tiết Top5</a></p><label>Tài liệu <select id="doc"><option value="">Tất cả</option><option>sawaco_dev</option><option>acb_dev2</option><option>hpg_dev3</option></select></label> <label>Kết quả <select id="verdict"><option value="">Tất cả</option><option>PASS</option><option>FAIL</option></select></label><p id="count"></p></header>'''+''.join(cards)+'''<script>const cards=Array.from(document.querySelectorAll('article'));function filter(){const d=document.getElementById('doc').value,v=document.getElementById('verdict').value;let n=0;for(const c of cards){c.hidden=!!((d&&c.dataset.doc!==d)||(v&&c.dataset.verdict!==v));if(!c.hidden)n++;}document.getElementById('count').textContent=n+' / '+cards.length+' ca';}['doc','verdict'].forEach(id=>document.getElementById(id).addEventListener('change',filter));filter();</script></html>'''
    with (RUN/'review_dashboard.html').open('x',encoding='utf8') as f:f.write(body)
    print(json.dumps({'status':'POST_LOCK_REVIEW_DASHBOARD_WRITTEN','cases':len(cards)}))
if __name__=='__main__':main()
