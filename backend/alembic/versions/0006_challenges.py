"""Challenge branches (M4): revisions, revision verdicts, claim revisions.

Revision ID: 0006_challenges
Revises: 0005_run_guard
Create Date: 2026-12-01

New tables only; nothing is backfilled. Verdicts and claim revisions are agent-proposed
(origin column) and constrained to a fixed vocabulary by CHECK constraints. The
comparison between branches is computed on read, not stored (ADR-006).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_challenges"
down_revision: str | None = "0005_run_guard"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "claim_revisions",
        sa.Column("claim_id", sa.String(length=40), nullable=False),
        sa.Column("revised_claim_id", sa.String(length=40), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("origin", sa.String(length=30), nullable=False),
        sa.CheckConstraint(
            "kind IN ('confirms', 'refines', 'weakens', 'contradicts', 'inconclusive')",
            name=op.f("ck_claim_revisions_known_kind"),
        ),
        sa.CheckConstraint(
            "claim_id != revised_claim_id", name=op.f("ck_claim_revisions_not_self")
        ),
        sa.ForeignKeyConstraint(
            ["claim_id"], ["claims.id"], name=op.f("fk_claim_revisions_claim_id_claims")
        ),
        sa.ForeignKeyConstraint(
            ["revised_claim_id"],
            ["claims.id"],
            name=op.f("fk_claim_revisions_revised_claim_id_claims"),
        ),
        sa.PrimaryKeyConstraint("claim_id", "revised_claim_id", name=op.f("pk_claim_revisions")),
    )
    op.create_table(
        "revisions",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("parent_run_id", sa.String(length=40), nullable=False),
        sa.Column("child_run_id", sa.String(length=40), nullable=False),
        sa.Column("challenge_message_id", sa.String(length=40), nullable=False),
        sa.Column("target_claim_id", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["challenge_message_id"],
            ["chat_messages.id"],
            name=op.f("fk_revisions_challenge_message_id_chat_messages"),
        ),
        sa.ForeignKeyConstraint(
            ["child_run_id"],
            ["analysis_runs.id"],
            name=op.f("fk_revisions_child_run_id_analysis_runs"),
        ),
        sa.ForeignKeyConstraint(
            ["parent_run_id"],
            ["analysis_runs.id"],
            name=op.f("fk_revisions_parent_run_id_analysis_runs"),
        ),
        sa.ForeignKeyConstraint(
            ["target_claim_id"], ["claims.id"], name=op.f("fk_revisions_target_claim_id_claims")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_revisions")),
        sa.UniqueConstraint("child_run_id", name=op.f("uq_revisions_child_run_id")),
    )
    with op.batch_alter_table("revisions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_revisions_parent_run_id"), ["parent_run_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_revisions_target_claim_id"), ["target_claim_id"], unique=False
        )

    op.create_table(
        "revision_verdicts",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("revision_id", sa.String(length=40), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("origin", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('confirms', 'refines', 'weakens', 'contradicts', 'inconclusive')",
            name=op.f("ck_revision_verdicts_known_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["revisions.id"],
            name=op.f("fk_revision_verdicts_revision_id_revisions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_revision_verdicts")),
        sa.UniqueConstraint("revision_id", name=op.f("uq_revision_verdicts_revision_id")),
    )


def downgrade() -> None:
    op.drop_table("revision_verdicts")
    with op.batch_alter_table("revisions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_revisions_target_claim_id"))
        batch_op.drop_index(batch_op.f("ix_revisions_parent_run_id"))

    op.drop_table("revisions")
    op.drop_table("claim_revisions")
