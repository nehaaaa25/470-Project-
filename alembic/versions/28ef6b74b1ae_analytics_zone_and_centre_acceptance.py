"""analytics zone and centre acceptance

Revision ID: 28ef6b74b1ae
Revises: 2316df2b6d66
Create Date: 2026-12-19 10:26:57.907602

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '28ef6b74b1ae'
down_revision: Union[str, Sequence[str], None] = ('99e616dccb0c', '2316df2b6d66')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('collection_record_items', schema=None) as batch_op:
        batch_op.add_column(sa.Column('accepted_weight_kg', sa.Double(), nullable=True))

    with op.batch_alter_table('collection_records', schema=None) as batch_op:
        batch_op.add_column(sa.Column('zone_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('centre_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('acceptance_status', sa.String(length=25), server_default='accepted', nullable=False))
        batch_op.create_index(op.f('ix_collection_records_acceptance_status'), ['acceptance_status'], unique=False)
        batch_op.create_index(op.f('ix_collection_records_centre_id'), ['centre_id'], unique=False)
        batch_op.create_index(op.f('ix_collection_records_zone_id'), ['zone_id'], unique=False)
        batch_op.create_foreign_key(op.f('fk_collection_records_centre_id_collection_centres'), 'collection_centres', ['centre_id'], ['id'], ondelete='SET NULL')
        batch_op.create_foreign_key(op.f('fk_collection_records_zone_id_service_zones'), 'service_zones', ['zone_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('collection_records', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('fk_collection_records_zone_id_service_zones'), type_='foreignkey')
        batch_op.drop_constraint(op.f('fk_collection_records_centre_id_collection_centres'), type_='foreignkey')
        batch_op.drop_index(op.f('ix_collection_records_zone_id'))
        batch_op.drop_index(op.f('ix_collection_records_centre_id'))
        batch_op.drop_index(op.f('ix_collection_records_acceptance_status'))
        batch_op.drop_column('acceptance_status')
        batch_op.drop_column('centre_id')
        batch_op.drop_column('zone_id')

    with op.batch_alter_table('collection_record_items', schema=None) as batch_op:
        batch_op.drop_column('accepted_weight_kg')
