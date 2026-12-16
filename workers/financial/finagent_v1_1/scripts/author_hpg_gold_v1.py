"""Authoring HPG source-only, DEV provisional; không retrieval/model/API.

Các câu hỏi dưới đây được soạn từ canonical source/PDF trước predictions.
Script không đọc C1/C3, facts, ranking, answers hoặc Gold của tài liệu khác.
"""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, localcontext, ROUND_HALF_UP
from difflib import SequenceMatcher
import csv
import hashlib
import json
from pathlib import Path
import re

OWN = Path(__file__).resolve().parents[1]
SOURCE = OWN / 'data/hpg_dev/attempt_20261013T130101Z_ba190105'
OUT = OWN / 'datasets/dev/hpg_gold_v1_20261027'
PDF = Path('D:/HPG_2025_Q2_6T_Soatxet_Congtyme.pdf')
DOC = 'doc_3b0499bb7800e3e9b24c63db'
PDF_SHA = '3b0499bb7800e3e9b24c63dbe1a7c4d9fe7bd44771e580f775742430a3af598e'
H1 = '2025-01-01/2025-06-30'
P = '2025-06-30'
P0 = '2024-12-31'
H0 = '2024-01-01/2024-06-30'
COUNTS = {'direct_table_lookup':15, 'table_comparison':8, 'derived_calculation':7,
          'multi_evidence':5, 'narrative':10, 'trap':5}
READS = []


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def read(p, jsonl=False):
    data=Path(p).read_bytes()
    READS.append({'path':str(p),'sha256':hashlib.sha256(data).hexdigest(),'role':'AUTHORIZED_CANONICAL_SOURCE'})
    return [json.loads(x) for x in data.decode('utf8').splitlines() if x.strip()] if jsonl else json.loads(data)


def write(name, value, jsonl=False):
    with (OUT/name).open('x',encoding='utf8',newline='\n') as f:
        if jsonl:
            for row in value:f.write(json.dumps(row,ensure_ascii=False)+'\n')
        else:
            json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')


def number(text):
    text=re.sub(r'<[^>]*>',' ',text).strip().replace('%','').strip()
    if text in {'','-','–','—','.','--','---'}:
        raise ValueError('Ambiguous value cannot become zero')
    sign=-1 if text.startswith('(') and text.endswith(')') else 1
    text=text.strip('()').replace('.','').replace(',','.')
    assert re.fullmatch(r'\d+(\.\d+)?',text),text
    return Decimal(text)*sign


def recompute(operation, inputs):
    with localcontext() as c:
        c.prec=50
        x={k:[Decimal(z) for z in v] if isinstance(v,list) else Decimal(v) for k,v in inputs.items()}
        if operation=='difference':return x['current']-x['previous']
        if operation=='growth_rate':return (x['current']-x['previous'])/x['previous']*100
        if operation=='share_percentage':return x['part']/x['total']*100
        if operation=='ratio_percentage':return x['numerator']/x['denominator']*100
        if operation=='margin':return x['profit']/x['revenue']*100
        if operation=='sum':return sum(x['items'],Decimal(0))
        raise ValueError(operation)


def main():
    assert not (OUT/'research_target_lock.json').exists(),'append-only target already locked'
    assert PDF.exists() and sha(PDF)==PDF_SHA
    registration=read(OWN/'datasets/dev/hpg_registration.json')
    manifest=read(SOURCE/'phase8/source_registry/document_manifest.json')
    intake=read(SOURCE/'intake_manifest.json')
    for x in [registration,manifest,intake]:assert x['source_document_id']==DOC
    assert manifest['pdf']['sha256']==registration['pdf_sha256']==intake['pdf_sha256']==PDF_SHA
    tables=read(SOURCE/'output/tables_reconstructed.json')['tables']
    structure=read(SOURCE/'output/report_structure.json')
    registry_rows=read(SOURCE/'phase8/source_registry/source_registry.jsonl',True)
    blocks=read(SOURCE/'phase8/source_registry/blocks.jsonl',True)
    cells=read(SOURCE/'phase8/source_registry/table_cells.jsonl',True)
    report_md=SOURCE/'output/report.md'
    READS.append({'path':str(report_md),'sha256':sha(report_md),'role':'AUTHORIZED_SOURCE_HASH_ONLY'})
    registry={r['source_unit_id']:r for r in registry_rows}
    assert len(registry)==len(registry_rows)==2663 and len(blocks)==391 and len(cells)==2272
    assert all(r['source_document_id']==DOC for r in registry_rows)
    tmap={t['table_id']:t for t in tables}
    cmap={((r.get('table') or {}).get('table_id'),(r.get('table') or {}).get('row'),
           (r.get('table') or {}).get('col')):r for r in cells}
    assert len(cmap)==len(cells)
    def cell(t,r,c):return cmap[f'table-{t}',r,c]['source_unit_id']
    def evidence(sid,unit,period,role='ANSWER_VALUE',quote=None):
        r=registry[sid];t=r.get('table') or {};q=r['text'] if quote is None else quote
        assert q and q in r['text']
        return {'source_type':'table' if r['source_type']=='table_cell' else 'text',
            'source_document_id':DOC,'source_unit_id':sid,'page':r['page'],'block_id':r['block_id'],
            'table_id':t.get('table_id'),'row':t.get('row'),'col':t.get('col'),'cell_id':r.get('cell_id'),
            'quote':q,'native_unit':unit,'period':period,'evidence_role':role,'grounding':r['grounding']}
    def context(ids):
        out=[];seen=set()
        # Chính canonical comparability disclosure xác định period cuối/đầu kỳ và scope riêng.
        for sid in ['text-35','text-43','text-70']+list(ids):
            if sid not in seen:
                out.append(evidence(sid,'không áp dụng','SOURCE_CONTEXT','SOURCE_CONTEXT'));seen.add(sid)
        for sid in ids:
            row=registry[sid]
            if row['source_type']!='table_cell':continue
            t=row['table'];tid=t['table_id'];rr=t['row']
            for c in cells:
                z=c['table']
                if z['table_id']==tid and (z['row']<=2 or (z['row']==rr and z['col']<2)):
                    cs=c['source_unit_id']
                    if cs not in seen and c['text'].strip():
                        out.append(evidence(cs,'không áp dụng','SOURCE_CONTEXT','SOURCE_CONTEXT'));seen.add(cs)
        return out
    qa=[]
    def add(q,cat,answer,ids,unit='VND',period=P,atype='numeric',components=None,calc=None,trap=None,quotes=None):
        n=len(qa)+1
        ev=[evidence(sid,unit,period,quote=(quotes or {}).get(sid)) for sid in ids]
        if components is None:
            components=[{'label':registry[sid]['text'],'value':str(number(registry[sid]['text'])),
                'kind':'numeric','source_unit_id':sid,'native_unit':unit,'period':period} for sid in ids] if atype=='numeric' else []
        qa.append({'id':f'HPG_H1_{n:03d}','question':q,'category':cat,'gold_answer':answer,
            'answer_type':atype,'unit':unit,'period':period,'scope':'riêng',
            'source_document_id':DOC,'answerable':True,'evidence':ev,
            'answer_components':components,'source_context':context(ids),'calculation':calc,'trap_note':trap,
            'draft_status':'AI_AUTHORED_SOURCE_ONLY_DEV_DRAFT_HUMAN_PENDING'})
    def lookup(q,t,r,c,unit='VND',period=P):
        sid=cell(t,r,c);add(q,'direct_table_lookup',str(number(registry[sid]['text'])),[sid],unit,period)
    lookup('Theo bảng cân đối kế toán riêng, tổng cộng tài sản của Hòa Phát tại ngày 30/6/2025 là bao nhiêu VND?',1,39,4)
    lookup('Tại ngày 30/6/2025, vốn chủ sở hữu trên bảng cân đối kế toán riêng của Hòa Phát là bao nhiêu VND?',2,14,4)
    lookup('Theo thuyết minh Tiền và các khoản tương đương tiền, số dư tiền gửi ngân hàng không kỳ hạn cuối ngày 30/6/2025 là bao nhiêu VND?',11,3,1)
    lookup('Khoản phải thu ngắn hạn của khách hàng tại ngày 30/6/2025 trên bảng cân đối kế toán riêng là bao nhiêu VND?',1,9,4)
    lookup('Theo bảng cân đối kế toán riêng tại ngày 30/6/2025, đầu tư tài chính dài hạn có giá trị bao nhiêu VND?',1,35,4)
    lookup('Theo thuyết minh tăng, giảm bất động sản đầu tư, tổng giá trị còn lại cuối kỳ 30/6/2025 là bao nhiêu VND?',22,12,2)
    lookup('Doanh thu thuần về cung cấp dịch vụ trong sáu tháng đầu năm 2025 trên báo cáo kết quả hoạt động kinh doanh riêng là bao nhiêu VND?',3,4,4,period=H1)
    lookup('Trong sáu tháng đầu năm 2025, doanh thu hoạt động tài chính trên báo cáo kết quả hoạt động kinh doanh riêng là bao nhiêu VND?',3,7,4,period=H1)
    lookup('Tại thuyết minh Chi phí sản xuất, kinh doanh theo yếu tố, chi phí nhân viên sáu tháng đầu năm 2025 là bao nhiêu VND?',37,2,1,period=H1)
    lookup('Tổng chi phí quản lý doanh nghiệp của kỳ sáu tháng kết thúc ngày 30/6/2025 trong thuyết minh là bao nhiêu VND?',40,7,1,period=H1)
    lookup('Lưu chuyển tiền thuần từ hoạt động kinh doanh trong sáu tháng đầu năm 2025 được trình bày với giá trị có dấu là bao nhiêu VND?',4,18,3,period=H1)
    lookup('Trên báo cáo lưu chuyển tiền tệ riêng cho sáu tháng kết thúc ngày 30/6/2025, dòng tiền thuần thuộc hoạt động đầu tư là bao nhiêu VND? Giữ nguyên dấu của số được trình bày.',4,27,3,period=H1)
    lookup('Theo thuyết minh Doanh thu hoạt động tài chính, lợi nhuận được chia từ các công ty con trong sáu tháng đầu năm 2025 là bao nhiêu VND?',38,2,1,period=H1)
    lookup('Vay ngắn hạn tại ngày 30/6/2025 trên bảng cân đối kế toán riêng của Hòa Phát là bao nhiêu VND?',2,10,4)
    lookup('Theo thuyết minh cổ phiếu, số cổ phiếu phổ thông đang lưu hành tại ngày 30/6/2025 là bao nhiêu cổ phiếu?',31,4,1,'cổ phiếu')
    def compare(q,a,b,labels,conclusion,period=P):
        ids=[cell(*a),cell(*b)]
        comps=[{'label':label,'value':str(number(registry[sid]['text'])),'kind':'numeric',
                'source_unit_id':sid,'native_unit':'VND','period':period} for sid,label in zip(ids,labels)]
        answer='; '.join(f"{c['label']}: {c['value']} VND" for c in comps)+'. '+conclusion
        add(q,'table_comparison',answer,ids,period=period,atype='comparison',components=comps)
    compare('Theo thuyết minh tiền, tổng tiền và các khoản tương đương tiền tại 30/6/2025 tăng hay giảm so với 31/12/2024? Nêu số dư ở cả hai ngày.',(11,5,1),(11,5,2),['30/6/2025','31/12/2024'],'Số dư tại 30/6/2025 cao hơn.','2025-06-30;2024-12-31')
    compare('Tại 30/6/2025, phải thu ngắn hạn của khách hàng từ các bên liên quan hay không phải từ các bên liên quan lớn hơn? Nêu giá trị của hai nhóm.',(14,4,1),(14,2,1),['Từ các bên liên quan','Không phải từ các bên liên quan'],'Nhóm từ các bên liên quan lớn hơn.')
    compare('Trong chi phí trả trước ngắn hạn tại 30/6/2025, chi phí quảng cáo hay chi phí thuê văn phòng cao hơn? Nêu hai số tiền.',(18,3,1),(18,4,1),['Chi phí quảng cáo','Chi phí thuê văn phòng'],'Chi phí quảng cáo cao hơn.')
    compare('Theo thuyết minh tài sản cố định hữu hình, giá trị còn lại của phương tiện vận chuyển và thiết bị văn phòng tại 30/6/2025 lần lượt là bao nhiêu VND, nhóm nào cao hơn?',(20,13,4),(20,13,3),['Phương tiện vận chuyển','Thiết bị văn phòng'],'Phương tiện vận chuyển cao hơn.')
    compare('Tổng giá vốn dịch vụ cung cấp trong sáu tháng đầu năm 2025 tăng hay giảm so với cùng kỳ 2024? Nêu giá vốn của cả hai kỳ.',(36,4,1),(36,4,2),['Sáu tháng đầu năm 2025','Sáu tháng đầu năm 2024'],'Giá vốn tăng.','2025-01-01/2025-06-30;2024-01-01/2024-06-30')
    compare('Trong doanh thu hoạt động tài chính sáu tháng đầu năm 2025, lợi nhuận được chia từ công ty con hay lãi tiền gửi, tiền cho vay cao hơn? Nêu hai số tiền.',(38,2,1),(38,3,1),['Lợi nhuận được chia từ công ty con','Lãi tiền gửi, tiền cho vay'],'Lợi nhuận được chia từ công ty con cao hơn.',H1)
    compare('Trên bảng cân đối kế toán riêng tại 30/6/2025, vay dài hạn hay vay ngắn hạn cao hơn? Nêu số dư hai khoản vay.',(2,13,4),(2,10,4),['Vay dài hạn','Vay ngắn hạn'],'Vay dài hạn cao hơn.')
    compare('Thù lao Thành viên Hội đồng Quản trị trong sáu tháng đầu năm 2025 tăng hay giảm so với sáu tháng đầu năm 2024? Nêu số tiền từng kỳ.',(51,2,1),(51,2,2),['Sáu tháng đầu năm 2025','Sáu tháng đầu năm 2024'],'Thù lao giảm.','2025-01-01/2025-06-30;2024-01-01/2024-06-30')
    formulas={'difference':'current - previous','growth_rate':'(current - previous) / previous * 100',
              'share_percentage':'part / total * 100','margin':'profit / revenue * 100','sum':'sum(items)'}
    def calc(q,op,locs,roles,unit,period=P,dp=None):
        ids=[cell(*z) for z in locs];values=[str(number(registry[s]['text'])) for s in ids]
        inputs={'items':values} if op=='sum' else dict(zip(roles,values))
        v=recompute(op,inputs)
        if dp is not None:v=v.quantize(Decimal(1).scaleb(-dp),rounding=ROUND_HALF_UP)
        trace={'operation':op,'formula':formulas[op],'inputs':inputs,'input_evidence':
            {role:{'source_unit_id':sid,'value':value,'native_unit':'VND','period':period}
             for role,sid,value in zip(roles,ids,values)},'result':str(v),'result_unit':unit,
            'decimal_precision':50,'round_decimal_places':dp,'rounding':'ROUND_HALF_UP'}
        add(q,'derived_calculation',str(v),ids,unit,period,atype='calculation',calc=trace,
            components=[{'label':role,'value':value,'kind':'numeric','source_unit_id':sid,
                'native_unit':'VND','period':period} for role,sid,value in zip(roles,ids,values)])
    calc('Lấy tổng cộng tài sản riêng tại 30/6/2025 trừ tổng cộng tài sản tại 31/12/2024. Chênh lệch là bao nhiêu VND?', 'difference',[(1,39,4),(1,39,5)],['current','previous'],'VND','2025-06-30;2024-12-31')
    calc('Tại 30/6/2025, tài sản ngắn hạn chiếm bao nhiêu phần trăm tổng cộng tài sản trên bảng cân đối kế toán riêng? Tính tài sản ngắn hạn / tổng tài sản × 100, làm tròn hai chữ số.', 'share_percentage',[(1,2,4),(1,39,4)],['part','total'],'%',dp=2)
    calc('Doanh thu thuần về cung cấp dịch vụ sáu tháng đầu năm 2025 tăng bao nhiêu phần trăm so với cùng kỳ năm 2024? Tính (kỳ này − kỳ trước) / kỳ trước × 100, làm tròn hai chữ số.', 'growth_rate',[(3,4,4),(3,4,5)],['current','previous'],'%','2025-01-01/2025-06-30;2024-01-01/2024-06-30',2)
    calc('Tính biên lợi nhuận gộp về cung cấp dịch vụ sáu tháng đầu năm 2025 bằng lợi nhuận gộp chia doanh thu thuần rồi nhân 100. Kết quả làm tròn hai chữ số là bao nhiêu phần trăm?', 'margin',[(3,6,4),(3,4,4)],['profit','revenue'],'%',H1,2)
    calc('Theo thuyết minh tiền tại 30/6/2025, cộng tiền mặt và tiền gửi ngân hàng không kỳ hạn được bao nhiêu VND?', 'sum',[(11,2,1),(11,3,1)],['item_1','item_2'],'VND')
    calc('Tại 30/6/2025, tổng nợ phải trả bằng bao nhiêu phần trăm vốn chủ sở hữu trên bảng cân đối kế toán riêng? Tính nợ phải trả / vốn chủ sở hữu × 100 và làm tròn hai chữ số.', 'share_percentage',[(2,2,4),(2,14,4)],['part','total'],'%',dp=2)
    calc('Lãi tiền gửi, tiền cho vay chiếm bao nhiêu phần trăm tổng doanh thu hoạt động tài chính trong sáu tháng đầu năm 2025? Tính khoản lãi / tổng doanh thu tài chính × 100, làm tròn hai chữ số.', 'share_percentage',[(38,3,1),(38,5,1)],['part','total'],'%',H1,2)
    def multi(q,locs,labels,period):
        ids=[cell(*z) for z in locs]
        comps=[{'label':label,'value':str(number(registry[sid]['text'])),'kind':'numeric',
                'source_unit_id':sid,'native_unit':'VND','period':period} for sid,label in zip(ids,labels)]
        add(q,'multi_evidence','; '.join(f"{c['label']}: {c['value']} VND" for c in comps),
            ids,period=period,atype='multi_evidence',components=comps)
    multi('Trong sáu tháng đầu năm 2025, tổng lợi nhuận kế toán trước thuế trên báo cáo kết quả kinh doanh và chỉ tiêu Lợi nhuận trước thuế trên báo cáo lưu chuyển tiền tệ riêng lần lượt là bao nhiêu VND?',[(3,15,4),(4,3,3)],['Lợi nhuận kế toán trước thuế trên BCKQKD','Lợi nhuận trước thuế trên BCLCTT'],H1)
    multi('Theo thuyết minh Doanh thu thuần về cung cấp dịch vụ, trong sáu tháng đầu năm 2025 tổng doanh thu cung cấp dịch vụ, tổng các khoản giảm trừ và doanh thu thuần lần lượt là bao nhiêu VND?',[(35,5,1),(35,8,1),(35,10,1)],['Tổng doanh thu','Các khoản giảm trừ','Doanh thu thuần'],H1)
    multi('Trong sáu tháng đầu năm 2025, Tiền thu từ đi vay trên báo cáo lưu chuyển tiền tệ riêng và tổng giao dịch Đi vay với các bên liên quan trong thuyết minh lần lượt được trình bày bao nhiêu VND?',[(5,2,3),(47,10,1)],['Tiền thu từ đi vay trên BCLCTT','Giao dịch Đi vay với các bên liên quan'],H1)
    multi('Trong sáu tháng đầu năm 2025, chi phí nhân viên tại thuyết minh Chi phí sản xuất, kinh doanh theo yếu tố và tại thuyết minh Chi phí quản lý doanh nghiệp lần lượt là bao nhiêu VND?',[(37,2,1),(40,2,1)],['Chi phí nhân viên theo yếu tố','Chi phí nhân viên trong quản lý doanh nghiệp'],H1)
    multi('Nêu số dư vay ngắn hạn, vay dài hạn tại 30/6/2025 trên bảng cân đối kế toán riêng và giá trị có dấu của Tiền trả nợ gốc vay trong sáu tháng đầu năm 2025 trên báo cáo lưu chuyển tiền tệ.',[(2,10,4),(2,13,4),(5,3,3)],['Vay ngắn hạn cuối kỳ','Vay dài hạn cuối kỳ','Tiền trả nợ gốc vay trong kỳ'],'2025-06-30;2025-01-01/2025-06-30')
    def narrative(q,sid,answer,quote=None,period=H1):
        add(q,'narrative',answer,[sid],'không áp dụng',period,atype='narrative',quotes={sid:quote} if quote else None)
    narrative('Theo phần thông tin khái quát, hoạt động chính thực tế của công ty mẹ Hòa Phát trong kỳ sáu tháng đầu năm 2025 gồm những hoạt động nào?','text-62','Kinh doanh dịch vụ cho thuê văn phòng, quảng cáo và đầu tư tài chính.','Hoạt động chính của Công ty trong kỳ là kinh doanh dịch vụ cho thuê văn phòng, quảng cáo, và đầu tư tài\nchính.')
    narrative('Theo chính sách kế toán HPG áp dụng trong báo cáo riêng sáu tháng đầu năm 2025, hàng tồn kho được xác định giá trị theo cơ sở nào, hạch toán và tính giá gốc bằng phương pháp nào?','text-81','Giá thấp hơn giữa giá gốc và giá trị thuần có thể thực hiện được; hạch toán kê khai thường xuyên; giá gốc theo bình quân gia quyền.')
    narrative('Trong báo cáo tài chính riêng sáu tháng đầu năm 2025, Hòa Phát khấu hao tài sản cố định hữu hình theo phương pháp nào?','text-87','Theo phương pháp đường thẳng dựa trên thời gian sử dụng ước tính.')
    narrative('Chính sách khấu hao quyền sử dụng đất lâu dài và quyền sử dụng đất có thời hạn của Hòa Phát khác nhau như thế nào?','text-92','Quyền sử dụng đất lâu dài không trích khấu hao; quyền sử dụng đất có thời hạn phân bổ theo đường thẳng dựa trên thời gian sử dụng đất.')
    narrative('Theo chính sách tài sản cố định vô hình, phần mềm máy tính được khấu hao theo phương pháp nào và trong khoảng thời gian bao lâu?','text-93','Theo phương pháp đường thẳng, từ 1,5 năm đến 6 năm.')
    narrative('Theo chính sách thuê tài sản của báo cáo riêng sáu tháng đầu năm 2025, khi nào một khoản thuê được xem là thuê tài chính?','text-88','Khi phần lớn các quyền lợi và rủi ro về quyền sở hữu tài sản được chuyển sang người đi thuê; các khoản thuê khác là thuê hoạt động.')
    narrative('Theo chính sách chi phí đi vay, những chi phí nào được vốn hóa vào tài sản và thời điểm ngừng cộng chi phí đó vào nguyên giá là khi nào?','text-115','Chi phí đi vay liên quan trực tiếp đến mua, đầu tư xây dựng hoặc sản xuất tài sản cần thời gian tương đối dài để hoàn thành được cộng vào nguyên giá cho đến khi tài sản được đưa vào sử dụng hoặc kinh doanh.')
    narrative('Theo chính sách ghi nhận doanh thu cung cấp dịch vụ, bốn điều kiện để xác định đáng tin cậy kết quả giao dịch gồm những gì?','text-110','Doanh thu xác định tương đối chắc chắn; có khả năng thu lợi ích kinh tế; xác định được phần công việc hoàn thành tại ngày bảng cân đối kế toán; xác định được chi phí phát sinh và chi phí để hoàn thành giao dịch.')
    narrative('Theo chính sách kế toán trong báo cáo riêng, doanh thu cổ tức được ghi nhận khi nào?','text-108','Khi quyền được nhận khoản thanh toán cổ tức của Công ty được xác lập.')
    narrative('Theo sự kiện sau ngày kết thúc kỳ kế toán, việc trả cổ tức bằng cổ phiếu được HOSE chấp thuận ngày nào và làm số lượng chứng khoán niêm yết tăng từ bao nhiêu lên bao nhiêu cổ phiếu?','text-210','Ngày 18/7/2025; tăng từ 6.396.250.200 lên 7.675.465.855 cổ phiếu, tăng thêm 1.279.215.655 cổ phiếu.',period='2025-07-18')
    def trap(q,t,r,c,unit,period,note):
        sid=cell(t,r,c);add(q,'trap',str(number(registry[sid]['text'])),[sid],unit,period,trap=note)
    trap('Trên báo cáo lưu chuyển tiền tệ riêng, tiền và tương đương tiền cuối kỳ của kỳ sáu tháng kết thúc ngày 30/6/2024 là bao nhiêu VND?',5,8,4,'VND','2024-06-30','Phân biệt cuối kỳ2024 với đầu kỳ2024 và cuối kỳ2025; không coi Số đầu kỳ bảng cân đối là cùng ngày30/6/2024.')
    trap('Tại 30/6/2025, tỷ lệ phần sở hữu của Hòa Phát tại Công ty Cổ phần Điện máy Gia dụng Hòa Phát là bao nhiêu phần trăm?',9,5,3,'%',P,'Đúng đơn vị phần trăm, công ty con cụ thể và ngày; không dùng giá trị đầu tư VND hoặc tỷ lệ2024.')
    trap('Theo thuyết minh tài sản cố định vô hình, giá trị còn lại của riêng Phần mềm máy tính tại 30/6/2025 là bao nhiêu VND?',21,13,2,'VND',P,'Phân biệt nguyên giá, hao mòn lũy kế, giá trị còn lại và cột Tổng với cột Phần mềm máy tính.')
    trap('Theo bảng thay đổi vốn chủ sở hữu, tổng vốn chủ sở hữu tại ngày 30/6/2024 là bao nhiêu VND?',29,6,5,'VND','2024-06-30','Phân biệt30/6/2024 với31/12/2024 và30/6/2025; lấy cộtTổng cộng.')
    trap('Trong thuyết minh Chi phí quản lý doanh nghiệp, chi phí nhân viên sáu tháng đầu năm 2024 là bao nhiêu VND?',40,2,2,'VND',H0,'Phân biệt kỳtrước2024 với2025 và costtheoyếutố ở thuyếtminh24 với costquảnlýdoanhnghiệp27.')
    assert len(qa)==50 and len({r['id'] for r in qa})==50
    assert Counter(r['category'] for r in qa)==COUNTS
    all_refs=0
    for r in qa:
        assert r['unit'] and r['period'] and r['answerable'] is True
        for e in r['evidence']+r['source_context']:
            z=registry[e['source_unit_id']];t=z.get('table') or {}
            assert e['source_document_id']==DOC and e['page']==z['page']
            assert e['block_id']==z['block_id'] and e['quote'] in z['text']
            for k in ['table_id','row','col']:assert e[k]==t.get(k)
            assert e['cell_id']==z.get('cell_id')
            all_refs+=1
        if r['calculation']:
            c=r['calculation'];v=recompute(c['operation'],c['inputs'])
            if c['round_decimal_places'] is not None:v=v.quantize(Decimal(1).scaleb(-c['round_decimal_places']),rounding=ROUND_HALF_UP)
            assert str(v)==r['gold_answer']==c['result']
            for e in c['input_evidence'].values():assert number(registry[e['source_unit_id']]['text'])==Decimal(e['value'])
    pairs=[]
    for i,a in enumerate(qa):
        for b in qa[i+1:]:
            ratio=SequenceMatcher(None,a['question'].lower(),b['question'].lower()).ratio()
            if ratio>=.92:pairs.append({'a':a['id'],'b':b['id'],'ratio':ratio})
    assert not pairs, pairs
    issue1=cell(19,2,1);issue2=cell(13,3,1)
    assert 'well-written CV' in registry[issue1]['text']
    assert registry[issue2]['text']=='89.765.849.400.000'
    excluded={issue1,issue2}
    assert not any(e['source_unit_id'] in excluded for r in qa for e in r['evidence'])
    validation={'status':'PASS_DETERMINISTIC_SOURCE_ONLY_DRAFT_VALIDATION','qa_count':50,'unique_ids':50,
        'category_counts':dict(Counter(r['category'] for r in qa)),'canonical_reference_checks':all_refs,
        'calculation_traces':7,'decimal_recomputation_matches':7,'unit_period_explicit':True,
        'near_duplicate_threshold':.92,'near_duplicate_pairs':pairs,'obvious_near_duplicates_manual_review':'PASS_DIFFERENT_METRICS_TASKS_PERIODS',
        'source_identity_verification':'PASS','global_parser_quality':'NOT_ACCEPTED_LOCALIZED_CORRUPTION_OBSERVED',
        'human_review_accepted':False,'new_api_calls':0,'predictions_executed_during_authoring':False}
    write('qa_gold_hpg_draft.jsonl',qa,True)
    projection=[{'qa_id':r['id'],'question':r['question']} for r in qa]
    assert all(set(r)=={'qa_id','question'} for r in projection)
    write('questions_inference.jsonl',projection,True)
    write('gold_draft_validation.json',validation)
    with (OUT/'gold_category_summary.csv').open('x',encoding='utf8',newline='') as f:
        w=csv.writer(f);w.writerow(['category','qa_count']);w.writerows(COUNTS.items())
    write('source_quality_issues.json',{'status':'LOCALIZED_PARSER_FINDINGS_PDF_VERIFIED','canonical_sources_modified':False,
        'issues':[{'source_unit_id':issue1,'page':24,'table_id':'table-19','row':2,'col':1,
            'parsed_text':registry[issue1]['text'],'pdf_observation':'PDF chỉ có header nhóm Các khoản phải thu và vùng trống, không có câu tiếng Anh vềCV.',
            'classification':'PARSER_HALLUCINATED_TEXT','excluded_as_Gold_value':True},
            {'source_unit_id':issue2,'page':21,'table_id':'table-13','row':3,'col':1,
            'parsed_text':registry[issue2]['text'],'pdf_observation':'PDF in89.765.849.440.000; canonical balance table-1 giá trị cũng89.765.849.440.000.',
            'classification':'PARSER_NUMERIC_TRANSCRIPTION_ERROR','excluded_as_Gold_value':True,
            'related_clean_Gold':'HPG_H1_005 dùng canonicalbalancep7đãPDFverify; khôngrepairtable13'}]})
    pages=[7,8,9,10,11,13,14,15,16,17,19,20,21,22,23,24,25,26,29,30,32,33,35,36,38,39]
    assert all((OUT/f'pdf_review/page_{p:03d}.png').exists() for p in pages)
    write('pdf_visual_review.json',{'canonical_pdf_sha256':PDF_SHA,'physical_pages_reviewed':pages,
        'method':'PyMuPDF1.3x rendering vàAIvisualreview từngtrang; khôngphải humanacceptance',
        'image_hashes':{f'pdf_review/page_{p:03d}.png':sha(OUT/f'pdf_review/page_{p:03d}.png') for p in pages}})
    write('gold_authoring_access_log.json',{'scope':'SOURCE_ONLY_AUTHORING_NO_PREDICTIONS','source_reads':READS,
        'canonical_pdf_read':True,'canonical_pdf_sha256':PDF_SHA,'visual_source_receipt':'pdf_visual_review.json',
        'forbidden_content_reads':0,'C1_C3_fact_catalog_reads':0,'ranking_prediction_reads':0,'Gemini_calls':0,
        'FPT_content_reads':0,'limitation':'Đây là explicit source-reader log và author declaration; không phải OSsandbox. Authoring ởagent độc lập không đọc prediction/candidates đểchọnQA.',
        'additional_metadata_only_reads':['datasets/dev/hpg_registration.json','docs/hpg_intake.md','intake_manifest.json'],
        'taxonomy_basis':'Distribution và supportedoperation class từ user/taskdefinition, không dùng DEV questionanswer content.'})
    review='''# HPG DEV Gold draft độc lập trước retrieval\n\nĐã soạn đúng50QA theo15/8/7/5/10/5 từ canonical HPG sources và PDF, không đọc C1/C3, facts, retrieval/ranking/predictions hoặc FPT. Đây là AI-authored draft, human review pending; không phải Gold final đã nghiệm thu.\n\nĐã kiểm26trangPDF liên quan, mọi canonicalID/page/table/row/col/quote resolve;7calculation traces recompute bằngDecimal50digits, giữ nativeunitVND/%/cổphiếu. Dấu gạch/ôtrống không chuyển0. Traps answerable, thử kỳ/cột/đơnvị/grossnet/chỉtiêu khác; không dựa trên expectedretrievalperformance.\n\nHai localized parser corruption được giữ nguyên source: table19p24 có EnglishCVtext không có trong PDF; table13p21 tổng đầu tư bị sai40.000VND. Xem source_quality_issues.json. Không dùng các cell lỗi làm Goldvalue; HPG005 dùng balancep7 có cùng chỉtiêu đã visualverify đúng. Không gọi parser toàn tài liệuPASS.\n\nHuman review cần kiểm wording/category, đủ ý của narrative, quan hệcomparativeperiod từtext70,7calculations và traps46–50. Câu001/024 cùngmetric nhưng khác lookup/difference; câu003/028 khác lookupcomponent/sum; câu009/034/050 phânbiệt yếu tố/quảnlý/kỳ. Không có near-duplicate rõràng; việc lặp source cho taskkhác là chủđích benchmark.\n\nresearch_target_lock.json chỉ khóa target nghiêncứu DEV trước lầnretrievalHPG mới, không phải ACBheldoutGoldfreeze, không tuyên bốhumanaccepted. Các issue sau này phảiappenderratum/version, không sửa targettheopredictions.\n'''
    with (OUT/'gold_human_review.md').open('x',encoding='utf8') as f:f.write(review)
    source_pins={str(SOURCE/p):sha(SOURCE/p) for p in ['output/report.md','output/report_structure.json',
        'output/tables_reconstructed.json','phase8/source_registry/document_manifest.json','phase8/source_registry/blocks.jsonl',
        'phase8/source_registry/table_cells.jsonl','phase8/source_registry/source_registry.jsonl']}
    lock={'status':'AI_AUTHORED_SOURCE_ONLY_DEV_TARGET_LOCKED_HUMAN_PENDING','dataset_id':'HPG_2025_H1_DEV_V11',
        'runner_dataset':'hpg_dev3','RESEARCH_TARGET_LOCKED':True,'DRAFT_LOCKED_BEFORE_FIRST_RETRIEVAL':True,
        'qa_count':50,'category_counts':COUNTS,'classification':'AI_AUTHORED_SOURCE_ONLY_DEV_TARGET',
        'gold_identifier_field':'id','inference_identifier_field':'qa_id','identifier_projection':'qa_id <- id',
        'gold_draft_path':str(OUT/'qa_gold_hpg_draft.jsonl'),'gold_draft_sha256':sha(OUT/'qa_gold_hpg_draft.jsonl'),
        'questions_inference_path':str(OUT/'questions_inference.jsonl'),'questions_inference_sha256':sha(OUT/'questions_inference.jsonl'),
        'canonical_pdf_path':str(PDF),'canonical_pdf_sha256':PDF_SHA,'source_document_id':DOC,
        'source_pins':source_pins,'human_review_accepted':False,'prior_HPG_predictions_read':False,
        'retrieval_executed_during_authoring':False,'Gemini_calls':0,'FPT_opened':False,
        'source_quality_scope':'SELECTED_EVIDENCE_PDF_CHECKED_NOT_GLOBAL_PARSER_ACCEPTANCE',
        'created_at':datetime.now(timezone.utc).isoformat(),
        'artifact_pins':{p.relative_to(OUT).as_posix():sha(p) for p in OUT.rglob('*') if p.is_file()}}
    write('research_target_lock.json',lock)
    print(json.dumps({'status':lock['status'],'qa_count':50,'lock_path':str(OUT/'research_target_lock.json'),
        'lock_sha256':sha(OUT/'research_target_lock.json'),'gold_sha256':lock['gold_draft_sha256'],
        'questions_sha256':lock['questions_inference_sha256']},ensure_ascii=False))


if __name__=='__main__':main()
