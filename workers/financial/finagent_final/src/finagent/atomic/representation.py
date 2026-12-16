"""Exact Phase9.2b representation; no held-out header overrides."""
from collections import defaultdict, Counter
import html
import json
import math
import re
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/colab_runtime_regression/atomic_source_bundle.json', 'artifact_sha256': '0d9056819ee53fb714cffa2590e6f7ec110ecfe2b4a10734bead7306d6a1e685', 'fragments': [{'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 73, 'source_line_end': 76, 'name': 'ImportFrom', 'source_sha256': '31b46e857dc7408c7645e8733b0d6dc044ca522a2fc2fb1a6fbecc166f06d5bd', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 79, 'source_line_end': 79, 'name': 'Import', 'source_sha256': '6a1da67899bb57ec2903c3f99953fe8beb48d7cdb0bcad6e6da6c0c01bec04da', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 80, 'source_line_end': 80, 'name': 'Import', 'source_sha256': 'ff3e4d4dcf7250cae8d622d77c9a6d69aefcf4ab04ef9920218fafe93c0f1991', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 81, 'source_line_end': 81, 'name': 'Import', 'source_sha256': 'b67c9ddef3e0c3715a3708ecfa296cc461a164bde94c8ba3fd112789b5bed926', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 82, 'source_line_end': 82, 'name': 'Import', 'source_sha256': '66ec018201fb03f10df19f1a56a1264beb2654e8f07c2f163f023ebd53a751e4', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 274, 'source_line_end': 274, 'name': 'EXPECTED_QA_COUNT', 'source_sha256': 'e66e8ef17f717df13ecc7364f61d20e2c19fea2dffbbc8005ada65ada2e33469', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 277, 'source_line_end': 279, 'name': 'MODEL_NAME', 'source_sha256': 'dad49a2dbba99af1e23a4d4985a48edb3e7617cb971d2853f41a240effd1f1db', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 282, 'source_line_end': 282, 'name': 'BATCH_SIZE', 'source_sha256': 'c50c3aa351ec59c7ca6193975a9890aa756c294aaccf87a313cf1eb34562c585', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 285, 'source_line_end': 285, 'name': 'MAX_SEQ_LENGTH', 'source_sha256': 'ced41f134200ce0e9134f008acde340fba954265265e6a9a296ad9f6fe03fe0b', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 288, 'source_line_end': 288, 'name': 'RRF_K', 'source_sha256': 'eac967b6ea12de269dcad0e64dec0e697b7992abf2349f21358e00be41a02a9a', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 388, 'source_line_end': 432, 'name': 'normalize_text', 'source_sha256': '78474e032f4b0fc7b67d779ae0ee6e6173a0ff69a3f697e8203870b037e3ae11', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 439, 'source_line_end': 441, 'name': 'DATE_PATTERN', 'source_sha256': '4348f69bfc790b4f28906497a9b4d8bbbf98b26dfb187b30406de2bb3f4c2111', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 444, 'source_line_end': 446, 'name': 'YEAR_PATTERN', 'source_sha256': 'cb2ff3b0dc3f1311a0a3335c979a745989f8937ad00f7a2ed1dacb31a3806fe0', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 449, 'source_line_end': 461, 'name': 'NUMERIC_PATTERN', 'source_sha256': '9fda430597d63d852bbf236c3af37979c17fd16af4ce8a74dd0359847b3a2d35', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 464, 'source_line_end': 477, 'name': 'is_date_like', 'source_sha256': 'eb1650172a3b9318ace3f1a3cd075d659841e126798c0d20ef871c265d712b47', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 480, 'source_line_end': 493, 'name': 'is_year_only', 'source_sha256': '12befbc11643d3f75142bcff3bf2f8c6490ec9ffbe795e8a46c92367f30a1ba6', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 496, 'source_line_end': 536, 'name': 'is_numeric_value', 'source_sha256': '2e5d1b8d13bf9b2503a9f544bf6d1db2689c91712c4318db51d4a8b7b8a79573', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 543, 'source_line_end': 546, 'name': 'TOKEN_PATTERN', 'source_sha256': '23441e2f7ba65478692cbed0ad8ca7f5525809f226725cbdfa338f018bd03a19', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 549, 'source_line_end': 564, 'name': 'bm25_tokenize', 'source_sha256': '518d553b0038aa350cb24d9cfb1cc7b8454fcb56eeeed62c01a074b2d5157520', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 644, 'source_line_end': 669, 'name': 'If', 'source_sha256': 'f86d8832019e0015b9e3528cd8736224b911b790175a833391c4195309a927ce', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 672, 'source_line_end': 685, 'name': 'TABLE_BY_ID', 'source_sha256': '571428493f267edf92b7cce0fe4748b7108a606738e90214294bf80af86de482', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 692, 'source_line_end': 701, 'name': 'SOURCE_BY_ID', 'source_sha256': '2bd3d0f26c5039dc1fb58edb2dc5884587060f6c7f9c8f96e72492cafd325e66', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 708, 'source_line_end': 708, 'name': 'CELL_META_BY_ID', 'source_sha256': 'f0a029382e932bd7fc1f942a079fb0dcc5050256b0891124897f41c77897b588', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 711, 'source_line_end': 773, 'name': 'For', 'source_sha256': '5f5e5e3225245285c20c9810cacf55117738369659432a17b1847d225f90f362', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 780, 'source_line_end': 797, 'name': 'get_matrix', 'source_sha256': 'ce0376d38383ee46e229cc8267bd8a4e2cfefb5fbf3e65ea59acad1a0af606dd', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 800, 'source_line_end': 866, 'name': 'matrix_value', 'source_sha256': '2b49821d45c3e99da85098354860768a0e8a84030ed3697ae54663bb18096647', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 892, 'source_line_end': 892, 'name': 'all_table_dates', 'source_sha256': '22c68f4fffc7e72587e1dad3a42dcec3f3a29fbf8a276b57f8d69f98b2603d4f', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 895, 'source_line_end': 960, 'name': 'For', 'source_sha256': '251bfede130e67b57b3ad13c99364959acbbfe579f388ed91f318529a6305145', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 963, 'source_line_end': 994, 'name': 'If', 'source_sha256': 'ff580234fd11e38640363bbcb22d6f073056d554c439a3e5b80b536f1a2ef0b7', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1042, 'source_line_end': 1086, 'name': 'infer_header_row_count', 'source_sha256': 'ce9a901b0df8185a7783d285c4816eedae36a6fa11a3c62d31e371f9aff4419f', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1089, 'source_line_end': 1098, 'name': 'HEADER_COUNT_BY_TABLE', 'source_sha256': '5addc0a73a973b34d804402eef1351163e3afb5dee831c0a173fb9d8dc1bef2c', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1105, 'source_line_end': 1161, 'name': 'column_header_path', 'source_sha256': 'f671f91982ced03690e2ab8f2c0e37f0599fe43c367cb4de1b5ffe9512ed036b', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1168, 'source_line_end': 1187, 'name': 'STRUCTURAL_HEADER_TERMS', 'source_sha256': 'd22ab8974b34814b94d329e1b261d70380206d18deaae5e55dfe639071650eee', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1190, 'source_line_end': 1221, 'name': 'is_structural_column', 'source_sha256': '1d179e84adb5490972e1bcc258c363c5638ea557f55541dcc8b23527723e9f64', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1228, 'source_line_end': 1342, 'name': 'row_label', 'source_sha256': 'b4a3f7a70b9213da7d89100e8007696df20eb357628b2c401532e7127ef33b91', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1352, 'source_line_end': 1501, 'name': 'add_period_aliases', 'source_sha256': '810ea12b0ef03769cb7062711bbd0c5861521b97668ec5f512ee2dc723fca94e', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1508, 'source_line_end': 1714, 'name': 'build_structure_table_candidate', 'source_sha256': 'eee37346d696e4075f9dd9c81e1757f4e9d055c0bb55b3d6504071bb86a01c2c', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1721, 'source_line_end': 1738, 'name': 'build_structure_narrative_candidate', 'source_sha256': '2d02a5e89f25d5b302d0e377e239032d2ba1ab26eb70734ec242be7102ec5c61', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1748, 'source_line_end': 1748, 'name': 'STRUCTURE_CANDIDATE_SETS', 'source_sha256': '384a29aebbac6009bef1448645ca658c944376125d53f7b59ef104a72729e5b5', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1751, 'source_line_end': 1751, 'name': 'STRUCTURE_FLAT', 'source_sha256': '92160e4df044f0b6fe80e9b909243624a64a967f0398ac2fcde9441ba0759675', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1754, 'source_line_end': 1754, 'name': 'filter_reason_counter', 'source_sha256': '003cc02cadbd13af2c6b1cb0befcde03f0f267c65be549f832b1afeee027b79a', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1757, 'source_line_end': 1757, 'name': 'old_candidate_count', 'source_sha256': '36fab565b4e5cbdedd2c663d59d40f4761cfcbf7dc0768e1802052708b7b4872', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1760, 'source_line_end': 1760, 'name': 'new_candidate_count', 'source_sha256': '6353390216af5711cfacfe0bf2723bdb40e6b5e2950a771bfaed51a2fb592a66', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 1763, 'source_line_end': 1970, 'name': 'For', 'source_sha256': 'b864f90f2d8c771484965f69d6ff5da24c237568ec5269fc516182078e0a45ac', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 2170, 'source_line_end': 2170, 'name': 'INSTANCE_ROWS', 'source_sha256': '907153789f6fe696cef5c1e8fe1e3bc738db97a2f3f817096d7343567951d10f', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 2173, 'source_line_end': 2173, 'name': 'QUESTION_ROWS', 'source_sha256': '37fe4fe14392075658d18a32871365caa97755d2be24f1540f6590574be09be3', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 2176, 'source_line_end': 2269, 'name': 'For', 'source_sha256': '220f2c8597b4b65a9227786b60ad8afaca214ae5adf613f0a1bfe6431dbd631f', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 2272, 'source_line_end': 2274, 'name': 'INSTANCES_BY_QA', 'source_sha256': '49510171e6383152c1b1f7a3aec55b335ec2c50b7c558e509b5df0d3f0b7aed7', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}, {'notebook': 'phase_9', 'cell_index': 6, 'source_line_start': 2277, 'source_line_end': 2285, 'name': 'For', 'source_sha256': 'd6aeca42a4356e135b334d669b07d4c791ca5c75570107633d5da755af80b5cd', 'cell_source_sha256': '98485f2e5592a306a70e9d792f31d04f3c3323a9275d0b37f4322f71d5250082', 'notebook_sha256': '77ceeb2bad878549e7aa425e74d7f1117eb8090044beaad984ae42c2e7bbf64e'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def structure_candidates(ORIGINAL_CANDIDATE_SETS, TABLES_RAW, SOURCE_REGISTRY):
    EXPECTED_QA_COUNT = 50
    MODEL_NAME = 'BAAI/bge-m3'
    BATCH_SIZE = 32
    MAX_SEQ_LENGTH = 1024
    RRF_K = 60

    def normalize_text(text):
        if text is None:
            return ''
        text = html.unescape(str(text))
        text = re.sub('<br\\s*/?>', ' ', text, flags=re.IGNORECASE)
        text = re.sub('<[^>]+>', ' ', text)
        text = text.replace('___', ' ')
        text = re.sub('\\s+', ' ', text)
        return text.strip()
    DATE_PATTERN = re.compile('\\b([0-3]?\\d)[/-]([01]?\\d)[/-](20\\d{2})\\b')
    YEAR_PATTERN = re.compile('^(19|20)\\d{2}$')
    NUMERIC_PATTERN = re.compile('\n    ^\\s*\n    [+-]?\n    \\(?\n    \\d\n    [\\d\\s.,]*\n    %?\n    \\)?\n    \\s*$\n    ', flags=re.VERBOSE)

    def is_date_like(text):
        text = normalize_text(text)
        return bool(DATE_PATTERN.search(text))

    def is_year_only(text):
        text = normalize_text(text)
        return bool(YEAR_PATTERN.fullmatch(text))

    def is_numeric_value(text):
        text = normalize_text(text)
        if not text:
            return False
        if is_date_like(text):
            return False
        if is_year_only(text):
            return False
        if not NUMERIC_PATTERN.fullmatch(text):
            return False
        return bool(re.search('\\d', text))
    TOKEN_PATTERN = re.compile('\\d+(?:[./,%-]\\d+)*|[^\\W\\d_]+', flags=re.UNICODE)

    def bm25_tokenize(text):
        return [token.lower() for token in TOKEN_PATTERN.findall(str(text or ''))]
    if isinstance(TABLES_RAW, dict):
        TABLE_ROWS = TABLES_RAW.get('tables') or []
    elif isinstance(TABLES_RAW, list):
        TABLE_ROWS = TABLES_RAW
    else:
        raise TypeError('Unsupported tables_reconstructed root.')
    TABLE_BY_ID = {table['table_id']: table for table in TABLE_ROWS if table.get('table_id')}
    SOURCE_BY_ID = {row['source_unit_id']: row for row in SOURCE_REGISTRY}
    CELL_META_BY_ID = {}
    for table in TABLE_ROWS:
        table_id = table.get('table_id')
        for cell in table.get('cells') or []:
            cell_id = cell.get('id')
            if not cell_id:
                continue
            CELL_META_BY_ID[cell_id] = {'table_id': table_id, 'page': table.get('page'), 'row': cell.get('row'), 'col': cell.get('col'), 'rowspan': cell.get('rowspan'), 'colspan': cell.get('colspan'), 'text': normalize_text(cell.get('markdown'))}

    def get_matrix(table):
        return table.get('matrix_expanded') or table.get('matrix_anchor') or []

    def matrix_value(matrix, row, col):
        if not isinstance(matrix, list):
            return ''
        if row is None or col is None:
            return ''
        if not 0 <= row < len(matrix):
            return ''
        values = matrix[row]
        if not isinstance(values, list):
            return ''
        if not 0 <= col < len(values):
            return ''
        return normalize_text(values[col])
    all_table_dates = []
    for table in TABLE_ROWS:
        matrix = get_matrix(table)
        for row in matrix:
            if not isinstance(row, list):
                continue
            for value in row:
                text = normalize_text(value)
                for match in DATE_PATTERN.finditer(text):
                    day = int(match.group(1))
                    month = int(match.group(2))
                    year = int(match.group(3))
                    if not (1 <= month <= 12 and 1 <= day <= 31):
                        continue
                    all_table_dates.append((year, month, day))
    if all_table_dates:
        REPORT_DATE = max(all_table_dates)
        REPORT_YEAR = REPORT_DATE[0]
        REPORT_MONTH = REPORT_DATE[1]
        REPORT_QUARTER = int(math.ceil(REPORT_MONTH / 3))
    else:
        REPORT_DATE = None
        REPORT_YEAR = None
        REPORT_MONTH = None
        REPORT_QUARTER = None

    def infer_header_row_count(table):
        matrix = get_matrix(table)
        if not matrix:
            return 0
        for row_index, row in enumerate(matrix):
            if not isinstance(row, list):
                continue
            numeric_count = sum((is_numeric_value(value) for value in row))
            if numeric_count > 0:
                return row_index
        return len(matrix)
    HEADER_COUNT_BY_TABLE = {table_id: infer_header_row_count(table) for table_id, table in TABLE_BY_ID.items()}

    def column_header_path(table_id, col):
        table = TABLE_BY_ID.get(table_id)
        if table is None:
            return []
        matrix = get_matrix(table)
        header_count = HEADER_COUNT_BY_TABLE.get(table_id, 0)
        values = []
        for row_index in range(header_count):
            value = matrix_value(matrix=matrix, row=row_index, col=col)
            if value and value not in values:
                values.append(value)
        return values
    STRUCTURAL_HEADER_TERMS = {'mã số', 'ma so', 'thuyết minh', 'thuyet minh', 'tm', 'stt', 'số tt', 'so tt', 'chỉ tiêu', 'chi tieu', 'nội dung', 'noi dung'}

    def is_structural_column(table_id, col):
        if col == 0:
            return True
        path = column_header_path(table_id, col)
        normalized_path = ' '.join((value.lower() for value in path))
        for term in STRUCTURAL_HEADER_TERMS:
            if term in normalized_path:
                return True
        return False

    def row_label(table_id, row, current_col):
        table = TABLE_BY_ID.get(table_id)
        if table is None:
            return ''
        matrix = get_matrix(table)
        candidates = []
        upper_col = min(current_col, len(matrix[row]) if 0 <= row < len(matrix) and isinstance(matrix[row], list) else current_col)
        for col in range(upper_col):
            value = matrix_value(matrix=matrix, row=row, col=col)
            if not value:
                continue
            if is_numeric_value(value):
                continue
            if value.lower() in {'tm', 'vnđ', 'vnd'}:
                continue
            candidates.append((col, value))
        if not candidates:
            return ''
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    def add_period_aliases(header_path):
        aliases = []
        joined = ' '.join(header_path).lower()
        if REPORT_YEAR is not None and 'năm nay' in joined:
            aliases.append(str(REPORT_YEAR))
        if REPORT_YEAR is not None and 'năm trước' in joined:
            aliases.append(str(REPORT_YEAR - 1))
        if REPORT_QUARTER is not None and 'quý' in joined and ('quý này' in joined or 'quy nay' in joined):
            aliases.append(f'Quý {REPORT_QUARTER}')
        if REPORT_YEAR is not None and REPORT_QUARTER is not None and ('quý này' in joined) and ('năm nay' in joined):
            aliases.append(f'Quý {REPORT_QUARTER} năm {REPORT_YEAR}')
        if REPORT_YEAR is not None and REPORT_QUARTER is not None and ('quý này' in joined) and ('năm trước' in joined):
            aliases.append(f'Quý {REPORT_QUARTER} năm {REPORT_YEAR - 1}')
        if REPORT_YEAR is not None and REPORT_QUARTER is not None and ('lũy kế' in joined):
            months = REPORT_QUARTER * 3
            aliases.append(f'Lũy kế {months} tháng')
            if 'năm nay' in joined:
                aliases.append(f'Lũy kế {months} tháng {REPORT_YEAR}')
            if 'năm trước' in joined:
                aliases.append(f'Lũy kế {months} tháng {REPORT_YEAR - 1}')
        return list(dict.fromkeys(aliases))

    def build_structure_table_candidate(candidate):
        candidate_id = candidate['candidate_id']
        meta = CELL_META_BY_ID.get(candidate_id)
        if meta is None:
            return (None, 'missing_cell_meta')
        table_id = meta['table_id']
        row = meta['row']
        col = meta['col']
        value = normalize_text(meta['text'])
        header_count = HEADER_COUNT_BY_TABLE.get(table_id, 0)
        if row is not None and row < header_count:
            return (None, 'header_cell')
        if is_structural_column(table_id, col):
            return (None, 'structural_column')
        if not is_numeric_value(value):
            return (None, 'non_numeric_table_cell')
        row_text = row_label(table_id=table_id, row=row, current_col=col)
        header_path = column_header_path(table_id=table_id, col=col)
        period_aliases = add_period_aliases(header_path)
        selector_parts = []
        if row_text:
            selector_parts.append(f'Chỉ tiêu: {row_text}')
        if header_path:
            selector_parts.append('Cột: ' + ' > '.join(header_path))
        if period_aliases:
            selector_parts.append('Kỳ: ' + ' | '.join(period_aliases))
        selector_parts.append(f'Giá trị: {value}')
        structure_candidate = {**candidate, 'candidate_role': 'data_cell', 'table_id': table_id, 'page': meta['page'], 'row': row, 'col': col, 'row_label': row_text, 'column_path': header_path, 'period_aliases': period_aliases, 'value': value, 'selector_text': '\n'.join(selector_parts)}
        return (structure_candidate, 'kept_data_cell')

    def build_structure_narrative_candidate(candidate):
        result = dict(candidate)
        result['candidate_role'] = 'text_block'
        return result
    STRUCTURE_CANDIDATE_SETS = []
    STRUCTURE_FLAT = []
    filter_reason_counter = Counter()
    old_candidate_count = 0
    new_candidate_count = 0
    for record in ORIGINAL_CANDIDATE_SETS:
        qa_id = record['qa_id']
        question = record.get('question') or ''
        new_candidates = []
        for candidate in record.get('candidates') or []:
            old_candidate_count += 1
            candidate_type = candidate.get('candidate_type')
            if candidate_type == 'table_cell':
                new_candidate, reason = build_structure_table_candidate(candidate)
                filter_reason_counter[reason] += 1
                if new_candidate is None:
                    continue
                new_candidates.append(new_candidate)
            else:
                filter_reason_counter['kept_text_block'] += 1
                new_candidates.append(build_structure_narrative_candidate(candidate))
        dedup = {}
        for candidate in new_candidates:
            candidate_id = candidate['candidate_id']
            previous = dedup.get(candidate_id)
            if previous is None:
                dedup[candidate_id] = candidate
            else:
                old_rank = previous.get('best_owner_rank', 999)
                new_rank = candidate.get('best_owner_rank', 999)
                if new_rank < old_rank:
                    dedup[candidate_id] = candidate
        new_candidates = list(dedup.values())
        new_candidates.sort(key=lambda candidate: (candidate.get('best_owner_rank', 999), 0 if candidate.get('candidate_role') == 'data_cell' else 1, candidate.get('page') or 10 ** 9, candidate['candidate_id']))
        new_candidate_count += len(new_candidates)
        new_record = {'qa_id': qa_id, 'question': question, 'retriever': record.get('retriever'), 'retrieval_top_k': record.get('retrieval_top_k'), 'retrieved_chunk_ids': record.get('retrieved_chunk_ids') or [], 'candidate_count': len(new_candidates), 'candidates': new_candidates}
        STRUCTURE_CANDIDATE_SETS.append(new_record)
        for candidate in new_candidates:
            STRUCTURE_FLAT.append({'qa_id': qa_id, 'question': question, **candidate})
    INSTANCE_ROWS = []
    QUESTION_ROWS = []
    for question_index, record in enumerate(STRUCTURE_CANDIDATE_SETS):
        qa_id = record['qa_id']
        question = record['question']
        QUESTION_ROWS.append({'question_index': question_index, 'qa_id': qa_id, 'question': question})
        for candidate in record['candidates']:
            INSTANCE_ROWS.append({'instance_index': len(INSTANCE_ROWS), 'instance_id': f"{qa_id}::{candidate['candidate_id']}", 'qa_id': qa_id, 'candidate_id': candidate['candidate_id'], 'candidate_type': candidate.get('candidate_type'), 'candidate_role': candidate.get('candidate_role'), 'selector_text': candidate.get('selector_text') or '', 'best_owner_rank': candidate.get('best_owner_rank') or 999, 'page': candidate.get('page'), 'table_id': candidate.get('table_id'), 'row': candidate.get('row'), 'col': candidate.get('col')})
    INSTANCES_BY_QA = defaultdict(list)
    for row in INSTANCE_ROWS:
        INSTANCES_BY_QA[row['qa_id']].append(row)
    return {'candidate_sets': STRUCTURE_CANDIDATE_SETS, 'flat_candidates': STRUCTURE_FLAT, 'instance_rows': INSTANCE_ROWS, 'question_rows': QUESTION_ROWS, 'instances_by_qa': dict(INSTANCES_BY_QA), 'metrics': {'original_instances': old_candidate_count, 'structure_instances': new_candidate_count, 'filter_reason_counts': dict(filter_reason_counter), 'report_date': REPORT_DATE, 'report_year': REPORT_YEAR, 'report_quarter': REPORT_QUARTER}}
