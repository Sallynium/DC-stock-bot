from services import twse


async def test_module_imports():
    assert hasattr(twse, "fetch_t86")
