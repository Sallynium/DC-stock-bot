"""資料庫三張核心實體表 (依 PRD 第 3 節 Schema 設計)。

註：alert_rules 與 tracked_tickers 額外攜帶 channel_id，
用於記錄通知/日報應推送的 Discord 頻道 (規格表未列但推送行為必需)。
"""
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Uuid,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class UserConfig(Base):
    """儲存各 Discord 伺服器中啟用此機器人的用戶基礎關聯資訊。"""

    __tablename__ = "users_config"

    guild_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (PrimaryKeyConstraint("guild_id", "user_id"),)


class TrackedTicker(Base):
    """每日盤後日報需要追蹤並推送的個股核心清單。"""

    __tablename__ = "tracked_tickers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    ticker: Mapped[str] = mapped_column(String(10))
    channel_id: Mapped[int] = mapped_column(BigInteger)  # 日報推送頻道
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["guild_id", "user_id"],
            ["users_config.guild_id", "users_config.user_id"],
        ),
    )


class AlertRule(Base):
    """觸價訂閱引擎核心配置。

    condition_type:
      PRICE_LT          跌破目標價
      PRICE_GT          漲破目標價
      KD_GOLDEN_CROSS   KD 黃金交叉
      BREAK_DOWN_MA     跌破均線 (搭配 ma_period)
    """

    __tablename__ = "alert_rules"

    alert_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[int] = mapped_column(BigInteger)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    channel_id: Mapped[int] = mapped_column(BigInteger)  # 觸價通知推送頻道
    ticker: Mapped[str] = mapped_column(String(10))
    condition_type: Mapped[str] = mapped_column(String(30))
    target_value: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    ma_period: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_triggered: Mapped[bool] = mapped_column(Boolean, default=False)


class NightScanSub(Base):
    """夜間策略掃描 (模組 H) 的推播頻道訂閱：channel 級、冪等。"""

    __tablename__ = "night_scan_subs"

    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MorningBriefSub(Base):
    """晨間美股/夜盤簡報 (模組 I) 的推播頻道訂閱：channel 級、冪等。"""

    __tablename__ = "morning_brief_subs"

    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
