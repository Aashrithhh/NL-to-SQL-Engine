"""create chat tables

Revision ID: e97dcf97ff70
Revises: 
Create Date: 2026-04-27 10:24:55.680635

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e97dcf97ff70'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ChatConversations",
        sa.Column("ConversationId", sa.String(length=128), nullable=False),
        sa.Column("UserId", sa.String(length=256), nullable=False),
        sa.Column("RowId", sa.Uuid(), nullable=True),
        sa.Column("CreatedAtUtc", sa.DateTime(), nullable=False),
        sa.Column("UpdatedAtUtc", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("ConversationId"),
    )
    op.create_index(
        "ix_ChatConversations_UserId",
        "ChatConversations",
        ["UserId"],
        unique=False,
    )
    op.create_table(
        "ChatMessages",
        sa.Column("Id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("ConversationId", sa.String(length=128), nullable=False),
        sa.Column("UserId", sa.String(length=256), nullable=False),
        sa.Column("RowId", sa.Uuid(), nullable=True),
        sa.Column("Role", sa.String(length=16), nullable=False),
        sa.Column("MessageText", sa.Text(), nullable=False),
        sa.Column("PayloadJson", sa.Text(), nullable=True),
        sa.Column("CreatedAtUtc", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["ConversationId"],
            ["ChatConversations.ConversationId"],
            name="FK_ChatMessages_ChatConversations",
        ),
        sa.PrimaryKeyConstraint("Id"),
    )
    op.create_index(
        "IX_ChatMessages_ConversationId",
        "ChatMessages",
        ["ConversationId", "Id"],
        unique=False,
    )
    op.create_index(
        "IX_ChatMessages_UserId",
        "ChatMessages",
        ["UserId"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("IX_ChatMessages_UserId", table_name="ChatMessages")
    op.drop_index("IX_ChatMessages_ConversationId", table_name="ChatMessages")
    op.drop_table("ChatMessages")
    op.drop_index("ix_ChatConversations_UserId", table_name="ChatConversations")
    op.drop_table("ChatConversations")
