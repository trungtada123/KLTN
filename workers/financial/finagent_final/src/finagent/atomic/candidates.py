"""Exact Phase9.1 candidates; explicit isolated lexical context."""
from collections import defaultdict, Counter
import html
import json
import math
import re
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/colab_runtime_regression/atomic_source_bundle.json', 'artifact_sha256': '0d9056819ee53fb714cffa2590e6f7ec110ecfe2b4a10734bead7306d6a1e685', 'fragments': [{'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 78, 'source_line_end': 81, 'name': 'ImportFrom', 'source_sha256': '31b46e857dc7408c7645e8733b0d6dc044ca522a2fc2fb1a6fbecc166f06d5bd', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 84, 'source_line_end': 84, 'name': 'Import', 'source_sha256': '6a1da67899bb57ec2903c3f99953fe8beb48d7cdb0bcad6e6da6c0c01bec04da', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 85, 'source_line_end': 85, 'name': 'Import', 'source_sha256': 'ff3e4d4dcf7250cae8d622d77c9a6d69aefcf4ab04ef9920218fafe93c0f1991', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 86, 'source_line_end': 86, 'name': 'Import', 'source_sha256': 'b67c9ddef3e0c3715a3708ecfa296cc461a164bde94c8ba3fd112789b5bed926', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 87, 'source_line_end': 87, 'name': 'Import', 'source_sha256': '66ec018201fb03f10df19f1a56a1264beb2654e8f07c2f163f023ebd53a751e4', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 239, 'source_line_end': 239, 'name': 'EXPECTED_QA_COUNT', 'source_sha256': 'e66e8ef17f717df13ecc7364f61d20e2c19fea2dffbbc8005ada65ada2e33469', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 242, 'source_line_end': 242, 'name': 'TOP_K', 'source_sha256': '50dd79d566d653db3f87295a3676b9c78b1ee6ccd85273e6e19772db0580bc8e', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 247, 'source_line_end': 247, 'name': 'MAX_LOCAL_CONTEXT_CHARS', 'source_sha256': '2bb22edfac2d8be16fa12a77bea7651107668dadf9d9b6c4e3a12cfb095d9d76', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 340, 'source_line_end': 370, 'name': 'normalize_space', 'source_sha256': '62b18bbbc0ea1c0468097f4713ea0bebf827fbe2eaa689aaf8bb2b30d79f1bbe', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 373, 'source_line_end': 383, 'name': 'normalize_key', 'source_sha256': '97ba7fd2b55be28f901e22a96bc1fbf358ea712a0a2abc42997bdfeb1f9098e1', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 386, 'source_line_end': 419, 'name': 'safe_int', 'source_sha256': '4e18f3f7e6b1c7011c6e7a6b8eb5d4a1e82cacbf1053e8e0d5e6aa50142cca60', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 595, 'source_line_end': 620, 'name': 'If', 'source_sha256': '6705724d99b40495c93442e55b5cbc7a73502e1be65209329888568c5bc70618', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 627, 'source_line_end': 636, 'name': 'C1_BY_ID', 'source_sha256': '8edbae3a9dc686fb7a293ff43b3210ee4bd33a61b78b5c0274a824427ddb2543', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 639, 'source_line_end': 648, 'name': 'PROVENANCE_BY_CHUNK', 'source_sha256': '4bbad6338747847deee752d48cf1aff0a24bebacef5c098901b9fdb3c27b8baa', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 651, 'source_line_end': 660, 'name': 'SOURCE_BY_ID', 'source_sha256': '2bd3d0f26c5039dc1fb58edb2dc5884587060f6c7f9c8f96e72492cafd325e66', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 663, 'source_line_end': 676, 'name': 'TABLE_BY_ID', 'source_sha256': 'cca69010ada518445b55d9aed5a4c6d7372a70300f380137cd64b9f9e6bf7e5e', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 679, 'source_line_end': 681, 'name': 'CELLS_BY_TABLE', 'source_sha256': '1a017d0fc3211117dc565c5e6b0b5f92dc96c67310e95b12f630d84980bdcb76', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 684, 'source_line_end': 712, 'name': 'For', 'source_sha256': 'fa954e0c42e0a91d87ca095a2c6c297c3450c9701ec75803604fc8d71957ae3e', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 719, 'source_line_end': 769, 'name': 'flatten_dict', 'source_sha256': 'a81aff593f9a634da7d02d1f860a0e9b09d7da45043687515d5850beba50e8c5', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 772, 'source_line_end': 839, 'name': 'find_field_value', 'source_sha256': 'bda168f9d0580b4eeb196b11f1db671ab2afe676d64729d39c8e8ad33e677d43', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 852, 'source_line_end': 852, 'name': 'C3_ROW_CONTEXT', 'source_sha256': '86f465f3afd13695243b6c050d8be92e51811b06200271aee167f91d48b7f651', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 855, 'source_line_end': 939, 'name': 'For', 'source_sha256': 'dc0cf17559e867b6fd61ac124f6134c0f15f7430ded0d3f933ddd5b4f6313f14', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 955, 'source_line_end': 1024, 'name': 'matrix_value', 'source_sha256': 'bac161618f8c570f1f00710ca30b25a154532dee85bbc561473ae5d5bfddcfbd', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1027, 'source_line_end': 1113, 'name': 'fallback_row_context', 'source_sha256': 'e28f86c9f8a5671e6085a9edca9b89f3c20cc863a391c54cf69e8061c8027979', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1116, 'source_line_end': 1201, 'name': 'fallback_column_context', 'source_sha256': 'a2c3aeee554d5b63940f42114ae850be88df9b5942bef73b9bc04cc563bc98fe', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1208, 'source_line_end': 1282, 'name': 'fallback_atomic_refs', 'source_sha256': '89ae43d2671cb2b33c9ccea620a10ca7ef20afd600aebaa5499a62f63dd64695', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1289, 'source_line_end': 1321, 'name': 'get_atomic_refs', 'source_sha256': '131894535b8d606b4d2fdcf979e4ffc0dff9ee21e652012907a064a980309378', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1328, 'source_line_end': 1345, 'name': 'result_rank', 'source_sha256': 'c5a6226ca1cadfe0a4a8dd8f579afb76121b1e9fc8ebe7a4bee5043abd850a99', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1348, 'source_line_end': 1366, 'name': 'get_question_text', 'source_sha256': '554531e1eb9a2438ccfffdb843472f3d8c8b3288001fe86eaac03e0228ec8fad', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1373, 'source_line_end': 1601, 'name': 'build_table_candidate', 'source_sha256': 'fe4d32b6d519df1aff62d2863a449e3ad711d4d90b17261a502d4ddb26671d03', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1608, 'source_line_end': 1751, 'name': 'build_text_candidate', 'source_sha256': '9a24478cf6ab926f34379b23e2478fe02212ab9b076e3bedb92bf4fa714e9529', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1758, 'source_line_end': 1798, 'name': 'build_candidate', 'source_sha256': 'e82a006adcbdc36faeebb552a611a88143efce8f3a68839b97cabed1a8e85a38', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1808, 'source_line_end': 1808, 'name': 'CANDIDATE_SET_ROWS', 'source_sha256': '2ac37882b0b350d61a0bd88cd085d1f5ea3f897f90df3cc7b8a72fa9015b8234', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1811, 'source_line_end': 1811, 'name': 'CANDIDATE_FLAT_ROWS', 'source_sha256': '8bd278f249412cccfb4774c69439c8dae0728093f4d4a1dc2b91549e65481b96', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1814, 'source_line_end': 1814, 'name': 'unresolved_chunk_ids', 'source_sha256': '8f62fffdb0634e13b2de2d95efffb4ef457f1139f3f886e6d7352b5c00d860cd', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1817, 'source_line_end': 1817, 'name': 'unresolved_source_refs', 'source_sha256': 'ca87f7c2e7fef5d95b16d05c7e09b2c8b2b3883e411c667536687ef1100af748', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1820, 'source_line_end': 1820, 'name': 'empty_source_units_skipped', 'source_sha256': '5bb95254a4da74cfe54062f5f85440021b5a3e4c9f3cd737a515aa747ddc37cd', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 3, 'source_line_start': 1823, 'source_line_end': 2066, 'name': 'For', 'source_sha256': '215e2e6921f2a83351210f9c8e73f26f683ad552bf29687b5abf1a4d431ca859', 'cell_source_sha256': '35bd0348390a2b7c8688cb9c053d96122aac6443d2eb92f16b3d2dfc669b6f34', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def generate_atomic_candidates(C1_ROWS, C3_ROWS, TABLES_RAW, SOURCE_REGISTRY, PROVENANCE_ROWS, R2_ROWS):
    EXPECTED_QA_COUNT = 50
    TOP_K = 5
    MAX_LOCAL_CONTEXT_CHARS = 1800

    def normalize_space(text):
        if text is None:
            return ''
        text = html.unescape(str(text))
        text = re.sub('<[^>]+>', ' ', text)
        text = re.sub('\\s+', ' ', text)
        return text.strip()

    def normalize_key(value):
        return re.sub('[^a-z0-9]', '', str(value).lower())

    def safe_int(value):
        if value is None:
            return None
        try:
            return int(value)
        except Exception:
            match = re.search('-?\\d+', str(value))
            if match:
                return int(match.group())
        return None
    if isinstance(TABLES_RAW, dict):
        TABLE_ROWS = TABLES_RAW.get('tables') or []
    elif isinstance(TABLES_RAW, list):
        TABLE_ROWS = TABLES_RAW
    else:
        raise TypeError('❌ Unsupported tables_reconstructed.json root.')
    C1_BY_ID = {row['chunk_id']: row for row in C1_ROWS}
    PROVENANCE_BY_CHUNK = {row['chunk_id']: row for row in PROVENANCE_ROWS}
    SOURCE_BY_ID = {row['source_unit_id']: row for row in SOURCE_REGISTRY}
    TABLE_BY_ID = {row['table_id']: row for row in TABLE_ROWS if row.get('table_id')}
    CELLS_BY_TABLE = defaultdict(list)
    for source in SOURCE_REGISTRY:
        if source.get('source_type') != 'table_cell':
            continue
        table_meta = source.get('table') or {}
        table_id = table_meta.get('table_id')
        if table_id:
            CELLS_BY_TABLE[table_id].append(source)

    def flatten_dict(obj, prefix=''):
        result = {}
        if not isinstance(obj, dict):
            return result
        for key, value in obj.items():
            full_key = f'{prefix}.{key}' if prefix else str(key)
            if isinstance(value, dict):
                result.update(flatten_dict(value, full_key))
            else:
                result[full_key] = value
        return result

    def find_field_value(row, aliases):
        flat = flatten_dict(row)
        normalized = {normalize_key(key): value for key, value in flat.items()}
        for alias in aliases:
            alias_norm = normalize_key(alias)
            if alias_norm in normalized:
                return normalized[alias_norm]
        for alias in aliases:
            alias_norm = normalize_key(alias)
            matches = [value for key, value in normalized.items() if key.endswith(alias_norm)]
            if len(matches) == 1:
                return matches[0]
        return None
    C3_ROW_CONTEXT = {}
    for row in C3_ROWS:
        table_id = find_field_value(row, aliases=['table_id', 'parent_table_id', 'block_id'])
        row_index = find_field_value(row, aliases=['row', 'row_index', 'table_row'])
        row_index = safe_int(row_index)
        content = normalize_space(row.get('content'))
        if table_id is None or row_index is None or (not content):
            continue
        key = (str(table_id), row_index)
        previous = C3_ROW_CONTEXT.get(key)
        if previous is None or len(content) > len(previous):
            C3_ROW_CONTEXT[key] = content

    def matrix_value(matrix, row, col):
        if not isinstance(matrix, list):
            return ''
        if row is None or col is None:
            return ''
        if not 0 <= row < len(matrix):
            return ''
        matrix_row = matrix[row]
        if not isinstance(matrix_row, list):
            return ''
        if not 0 <= col < len(matrix_row):
            return ''
        value = matrix_row[col]
        return normalize_space(value)

    def fallback_row_context(table_id, row_index):
        table = TABLE_BY_ID.get(table_id)
        if table is None:
            return ''
        matrix = table.get('matrix_expanded') or table.get('matrix_anchor') or []
        if not (isinstance(matrix, list) and 0 <= row_index < len(matrix)):
            return ''
        values = []
        for value in matrix[row_index]:
            value = normalize_space(value)
            if value and (not values or value != values[-1]):
                values.append(value)
        return ' | '.join(values)

    def fallback_column_context(table_id, row_index, col_index):
        """
    Deterministic fallback only.

    Uses up to the first two rows ABOVE the candidate row.
    Does not use Gold and does not inspect question content.
    """
        table = TABLE_BY_ID.get(table_id)
        if table is None:
            return ''
        matrix = table.get('matrix_expanded') or table.get('matrix_anchor') or []
        if row_index is None or col_index is None:
            return ''
        upper_bound = min(row_index, 2)
        values = []
        for header_row in range(upper_bound):
            value = matrix_value(matrix=matrix, row=header_row, col=col_index)
            if value and value not in values:
                values.append(value)
        return ' > '.join(values)

    def fallback_atomic_refs(chunk_id):
        chunk = C1_BY_ID.get(chunk_id)
        if chunk is None:
            return []
        source_type = chunk.get('source_type')
        if source_type == 'text':
            return list(dict.fromkeys(chunk.get('source_block_ids') or []))
        if source_type == 'table':
            table_id = chunk.get('block_id') or chunk.get('table_id')
            if not table_id:
                return []
            return [source['source_unit_id'] for source in CELLS_BY_TABLE.get(table_id, [])]
        return []

    def get_atomic_refs(chunk_id):
        provenance = PROVENANCE_BY_CHUNK.get(chunk_id)
        if provenance is not None:
            refs = provenance.get('atomic_source_refs') or []
            if refs:
                return list(dict.fromkeys(refs))
        return fallback_atomic_refs(chunk_id)

    def result_rank(result, default_rank):
        rank = result.get('rank')
        if rank is None:
            return default_rank
        return safe_int(rank) or default_rank

    def get_question_text(result_record):
        return result_record.get('question') or result_record.get('query') or ''

    def build_table_candidate(source, owner_records):
        source_id = source['source_unit_id']
        table_meta = source.get('table') or {}
        table_id = table_meta.get('table_id') or source.get('block_id')
        row_index = safe_int(table_meta.get('row'))
        col_index = safe_int(table_meta.get('col'))
        value = normalize_space(source.get('text'))
        row_context = C3_ROW_CONTEXT.get((str(table_id), row_index)) if table_id is not None and row_index is not None else None
        row_context_source = 'C3' if row_context else 'tables_reconstructed_fallback'
        if not row_context:
            row_context = fallback_row_context(table_id=table_id, row_index=row_index)
        column_context = fallback_column_context(table_id=table_id, row_index=row_index, col_index=col_index)
        selector_parts = ['[TABLE_CELL]', f"PAGE: {source.get('page')}", f'TABLE_ID: {table_id}', f'ROW: {row_index}', f'COL: {col_index}']
        if column_context:
            selector_parts.append(f'COLUMN_CONTEXT: {column_context}')
        if row_context:
            selector_parts.append(f'ROW_CONTEXT: {row_context}')
        selector_parts.append(f'VALUE: {value}')
        selector_text = '\n'.join(selector_parts)
        owner_records = sorted(owner_records, key=lambda item: item['rank'])
        return {'candidate_id': source_id, 'candidate_type': 'table_cell', 'source_document_id': source.get('source_document_id'), 'source_unit_id': source_id, 'page': source.get('page'), 'block_id': source.get('block_id'), 'table_id': table_id, 'row': row_index, 'col': col_index, 'rowspan': table_meta.get('rowspan'), 'colspan': table_meta.get('colspan'), 'value': value, 'row_context': row_context, 'row_context_source': row_context_source, 'column_context': column_context, 'selector_text': selector_text, 'owner_chunks': owner_records, 'best_owner_rank': min((item['rank'] for item in owner_records))}

    def build_text_candidate(source, owner_records):
        source_id = source['source_unit_id']
        block_text = normalize_space(source.get('text'))
        owner_records = sorted(owner_records, key=lambda item: item['rank'])
        best_owner_chunk_id = owner_records[0]['chunk_id']
        best_owner_chunk = C1_BY_ID.get(best_owner_chunk_id)
        local_context = normalize_space((best_owner_chunk or {}).get('content'))
        if len(local_context) > MAX_LOCAL_CONTEXT_CHARS:
            local_context = local_context[:MAX_LOCAL_CONTEXT_CHARS] + ' ...'
        selector_parts = ['[TEXT_BLOCK]', f"PAGE: {source.get('page')}", f"BLOCK_ID: {source.get('block_id')}", f'TEXT: {block_text}']
        if local_context:
            selector_parts.append(f'LOCAL_C1_CONTEXT: {local_context}')
        return {'candidate_id': source_id, 'candidate_type': 'text_block', 'source_document_id': source.get('source_document_id'), 'source_unit_id': source_id, 'page': source.get('page'), 'block_id': source.get('block_id'), 'table_id': None, 'row': None, 'col': None, 'value': block_text, 'local_context': local_context, 'selector_text': '\n'.join(selector_parts), 'owner_chunks': owner_records, 'best_owner_rank': min((item['rank'] for item in owner_records))}

    def build_candidate(source, owner_records):
        source_type = source.get('source_type')
        text = normalize_space(source.get('text'))
        if not text:
            return None
        if source_type == 'table_cell':
            return build_table_candidate(source=source, owner_records=owner_records)
        return build_text_candidate(source=source, owner_records=owner_records)
    CANDIDATE_SET_ROWS = []
    CANDIDATE_FLAT_ROWS = []
    unresolved_chunk_ids = set()
    unresolved_source_refs = set()
    empty_source_units_skipped = 0
    for result_record in R2_ROWS:
        qa_id = result_record['qa_id']
        question = get_question_text(result_record)
        top_results = (result_record.get('results') or [])[:TOP_K]
        owners_by_source_ref = defaultdict(list)
        retrieved_chunk_ids = []
        for fallback_rank, result in enumerate(top_results, start=1):
            chunk_id = result.get('chunk_id')
            if not chunk_id:
                continue
            rank = result_rank(result, fallback_rank)
            retrieved_chunk_ids.append(chunk_id)
            atomic_refs = get_atomic_refs(chunk_id)
            if not atomic_refs:
                unresolved_chunk_ids.add(chunk_id)
            for source_ref in atomic_refs:
                owners_by_source_ref[source_ref].append({'chunk_id': chunk_id, 'rank': rank})
        candidates = []
        for source_ref, owner_records in owners_by_source_ref.items():
            source = SOURCE_BY_ID.get(source_ref)
            if source is None:
                unresolved_source_refs.add(source_ref)
                continue
            candidate = build_candidate(source=source, owner_records=owner_records)
            if candidate is None:
                empty_source_units_skipped += 1
                continue
            candidates.append(candidate)
        candidates.sort(key=lambda item: (item['best_owner_rank'], 0 if item['candidate_type'] == 'table_cell' else 1, item.get('page') or 10 ** 9, str(item.get('table_id') or ''), item.get('row') if item.get('row') is not None else 10 ** 9, item.get('col') if item.get('col') is not None else 10 ** 9, item['candidate_id']))
        candidate_record = {'qa_id': qa_id, 'question': question, 'retriever': 'R2_HYBRID', 'retrieval_top_k': TOP_K, 'retrieved_chunk_ids': retrieved_chunk_ids, 'candidate_count': len(candidates), 'candidates': candidates}
        CANDIDATE_SET_ROWS.append(candidate_record)
        for candidate in candidates:
            flat_record = {'qa_id': qa_id, 'question': question}
            flat_record.update(candidate)
            CANDIDATE_FLAT_ROWS.append(flat_record)
    return {'candidate_sets': CANDIDATE_SET_ROWS, 'flat_candidates': CANDIDATE_FLAT_ROWS, 'metrics': {'c3_row_contexts': len(C3_ROW_CONTEXT), 'unresolved_chunk_ids': sorted(unresolved_chunk_ids), 'unresolved_source_refs': sorted(unresolved_source_refs), 'empty_source_units_skipped': empty_source_units_skipped}}
