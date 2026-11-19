"""Whole-market durable checkpoints, aggregate manifests and latest projection."""
import sqlalchemy as sa
from alembic import op

revision = '0018_full_market'
down_revision = '0017_market_etl_runs'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('market_runtime',sa.Column('id',sa.String(32),primary_key=True),
        sa.Column('heartbeat_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('data',sa.JSON(),nullable=False))
    op.create_table('market_symbol_sync',
        sa.Column('instrument_id',sa.String(36),sa.ForeignKey('instruments.id'),primary_key=True),
        sa.Column('status',sa.String(24),nullable=False),
        sa.Column('last_success_at',sa.DateTime(timezone=True)),
        sa.Column('last_full_at',sa.DateTime(timezone=True)),
        sa.Column('next_retry_at',sa.DateTime(timezone=True)),
        sa.Column('last_history_end',sa.String(10)),sa.Column('error_code',sa.String(80)),
        sa.Column('attempts',sa.Integer(),nullable=False),sa.Column('rows',sa.Integer(),nullable=False),
        sa.Column('revision_id',sa.String(36),sa.ForeignKey('market_data_revisions.id')),
        sa.Column('feature_build_id',sa.String(36),sa.ForeignKey('market_feature_builds.id')),
        sa.Column('quality',sa.JSON(),nullable=False))
    op.create_table('market_full_snapshots',
        sa.Column('snapshot_id',sa.String(128),sa.ForeignKey('dataset_snapshots.id'),primary_key=True),
        sa.Column('universe_id',sa.String(36),sa.ForeignKey('universe_versions.id'),nullable=False),
        sa.Column('manifest',sa.JSON(),nullable=False))
    op.create_table('market_latest_quotes',
        sa.Column('instrument_id',sa.String(36),sa.ForeignKey('instruments.id'),primary_key=True),
        sa.Column('event_time',sa.DateTime(timezone=True),nullable=False),
        sa.Column('available_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('price',sa.Numeric(24,6),nullable=False),
        sa.Column('volume',sa.BigInteger(),nullable=False),
        sa.Column('ref_price',sa.Numeric(24,6)),sa.Column('channel',sa.String(24),nullable=False))


def downgrade():
    for table in ['market_latest_quotes','market_full_snapshots','market_symbol_sync','market_runtime']:
        op.drop_table(table)
