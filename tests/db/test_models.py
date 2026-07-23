from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from db.models import Base, MorningBriefSub, NightScanSub


async def test_night_scan_sub_roundtrip(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        session.add(NightScanSub(channel_id=123, guild_id=456))
        await session.commit()

    async with factory() as session:
        row = await session.get(NightScanSub, 123)

    assert row is not None
    assert row.guild_id == 456
    assert row.created_at is not None
    await engine.dispose()


async def test_morning_brief_sub_roundtrip(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test2.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        session.add(MorningBriefSub(channel_id=789, guild_id=456))
        await session.commit()

    async with factory() as session:
        row = await session.get(MorningBriefSub, 789)

    assert row is not None
    assert row.guild_id == 456
    assert row.created_at is not None
    await engine.dispose()
