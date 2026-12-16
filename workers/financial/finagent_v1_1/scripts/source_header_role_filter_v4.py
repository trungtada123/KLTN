"""Tách tên vai trò cột khỏi section heading, không đổi source hay ranking rule.

V3 có thể nhận header cột `Thuyết minh` thành tiêu đề bảng. Chỉ loại feature
được sinh từ header cell và khớp trọn tên vai trò cột đã định nghĩa ở catalog.
Các heading ngoài bảng, tên thuyết minh cụ thể và mọi feature khác giữ nguyên.
"""
from copy import deepcopy

try:
    from scripts import source_witness_period_catalog_v2 as period
except ModuleNotFoundError:
    import source_witness_period_catalog_v2 as period


REVISION = 'source_header_role_filter_v4'


def filter_header_role_features(metadata):
    result = deepcopy(metadata)
    for item in result['candidates'].values():
        kept, removed = [], []
        for feature in item['headings']:
            phrase = feature['phrase']
            literal_role = (period._NON_DATA.fullmatch(phrase)
                            or period._HEADER_LABEL.fullmatch(phrase))
            if (feature['proof'].get('kind') == 'CANONICAL_TABLE_HEADER_SECTION'
                    and literal_role):
                removed.append(feature)
            else:
                kept.append(feature)
        item['headings'] = kept
        item['header_role_exclusions_v4'] = removed
        item.pop('source_proof_sha256', None)
        item['source_proof_sha256'] = period.base._hash(item)
    result['header_role_filter_revision'] = REVISION
    result.pop('catalog_sha256', None)
    result['catalog_sha256'] = period.base._hash(result)
    return result
