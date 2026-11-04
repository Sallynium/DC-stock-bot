"""全域設定：統一以 os.getenv() 安全讀取環境變數，並提供 Fallback 機制。"""
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

# Discord 憑證
DISCORD_TOKEN: str = os.getenv("DISCORD_TOKEN", "")
COMMAND_PREFIX: str = os.getenv("COMMAND_PREFIX", "/")

# 金融數據與 AI 金鑰
FINMIND_API_KEY: str = os.getenv("FINMIND_API_KEY", "")
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
FUGLE_API_KEY: str = os.getenv("FUGLE_API_KEY", "")  # 選填備用行情接口
MARKETAUX_API_KEY: str = os.getenv("MARKETAUX_API_KEY", "")  # 選填；晨間簡報新聞來源


def env_bool(name: str, default: bool) -> bool:
    """環境變數布林解析：false/0/no (不分大小寫) 為 False，true/1/yes 為 True。"""
    raw = os.getenv(name)
    if raw is None:
        return default
    text = raw.strip().lower()
    if text in ("false", "0", "no"):
        return False
    if text in ("true", "1", "yes"):
        return True
    return default


# 永豐金 Shioaji (只作行情/查詢；simulation=True 為安全帶，行情數據仍為真實)
SHIOAJI_API_KEY: str = os.getenv("SHIOAJI_API_KEY", "")
SHIOAJI_SECRET_KEY: str = os.getenv("SHIOAJI_SECRET_KEY", "")
SHIOAJI_SIMULATION: bool = env_bool("SHIOAJI_SIMULATION", default=True)

# 資料庫連線：PostgreSQL (Railway 等平台的附加元件)；本地開發 fallback 至 SQLite。
# 各平台的 Postgres 附加元件給的 DATABASE_URL 多為標準 libpq scheme
# (postgres:// 或 postgresql://)，但這裡用 asyncpg driver，需要
# postgresql+asyncpg:// scheme，故在此正規化，不需手動改環境變數的值。
_raw_database_url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///stockbot.db")
if _raw_database_url.startswith("postgres://"):
    _raw_database_url = "postgresql+asyncpg://" + _raw_database_url[len("postgres://"):]
elif _raw_database_url.startswith("postgresql://"):
    _raw_database_url = "postgresql+asyncpg://" + _raw_database_url[len("postgresql://"):]
DATABASE_URL: str = _raw_database_url

# Gemini 模型：用 Google 維護的滾動別名而非釘死版本號，避免版本下架時整支程式炸掉
# (2026-07-16 實測：gemini-2.5-flash/-flash-lite 皆已對新金鑰回 404「不再提供」；
#  gemini-2.5-pro 免費方案配額為 0，回 429；gemini-flash-latest 兩者皆正常且支援 structured output)
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-flash-latest")
GEMINI_FILTER_MODEL: str = os.getenv("GEMINI_FILTER_MODEL", "gemini-flash-latest")

# 全局時區 (金融交易時間強依賴)
TZ_NAME: str = os.getenv("TZ", "Asia/Taipei")
TAIPEI_TZ = ZoneInfo(TZ_NAME)

# 交易時段參數 (台股)
MARKET_OPEN_HOUR = 9
MARKET_CLOSE_HOUR = 13
MARKET_CLOSE_MINUTE = 30
