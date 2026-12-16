"""Create a reviewed, versioned pilot configuration; never hot-reload a service."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]


def main():
    from finagent_onboarding.catalog import create_runtime_config
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-config', type=Path, default=ROOT / 'configs/pilot_a_layered.local.json')
    parser.add_argument('--source-manifest', action='append', type=Path, required=True)
    parser.add_argument('--output-config', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(create_runtime_config(args.base_config, args.source_manifest, args.output_config,
                                         project_root=ROOT), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
