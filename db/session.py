"""SQLAlchemy 異步引擎與 Session 工廠。"""
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import config
from db.models import Base

engine = create_async_engine(config.DATABASE_URL, pool_pre_ping=True)

SessionFactory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def init_db() -> None:
    """啟動時建立三張核心表 (若不存在)。"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
