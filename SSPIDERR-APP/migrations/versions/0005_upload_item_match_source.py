"""Record how each uploaded song was identified: Shazam, the file's tags, or its filename.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-02
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("upload_job_items") as batch:
        batch.add_column(sa.Column("match_source", sa.String(length=20), nullable=True))
    # Everything recognised before this change came from Shazam.
    op.execute("UPDATE upload_job_items SET match_source = 'shazam' WHERE recognized = TRUE")


def downgrade():
    with op.batch_alter_table("upload_job_items") as batch:
        batch.drop_column("match_source")
