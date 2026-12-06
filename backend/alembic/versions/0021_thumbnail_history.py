"""Keep generations of video thumbnails."""
from alembic import op
import sqlalchemy as sa

revision = "0021_thumbnail_history"
down_revision = "0020_chat_video_offset_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("videos", sa.Column("thumbnail_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_videos_thumbnail_checked_at", "videos", ["thumbnail_checked_at"])
    op.create_table(
        "video_thumbnails",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("video_id", sa.Integer(), sa.ForeignKey("videos.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_url", sa.String(2000)),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("file_path", sa.String(2000), nullable=False),
        sa.Column("content_type", sa.String(40), nullable=False, server_default="image/jpeg"),
        sa.Column("size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("video_status", sa.String(40)),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_video_thumbnails_video_id", "video_thumbnails", ["video_id"])
    op.add_column("channels", sa.Column("avatar_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "channel_icons",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("channel_id", sa.Integer(), sa.ForeignKey("channels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_url", sa.String(2000)),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("file_path", sa.String(2000), nullable=False),
        sa.Column("content_type", sa.String(40), nullable=False, server_default="image/jpeg"),
        sa.Column("size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_channel_icons_channel_id", "channel_icons", ["channel_id"])


def downgrade() -> None:
    op.drop_table("channel_icons")
    op.drop_column("channels", "avatar_checked_at")
    op.drop_table("video_thumbnails")
    op.drop_index("ix_videos_thumbnail_checked_at", table_name="videos")
    op.drop_column("videos", "thumbnail_checked_at")
