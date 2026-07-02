"""Gemini AI 股評大師引擎 (PRD 模組 C：結構化 Prompt 注入工程)。

三大角色定位嚴格依規格書定義，並實作「數據空值安全閥」：
新聞/舆情 Context 缺失時自動替換為量價籌碼純數理解析指令，防止幻覺。
"""
from __future__ import annotations

import logging

from google import genai
from google.genai import types

import config

logger = logging.getLogger(__name__)

_client: genai.Client | None = None

NO_NEWS_FALLBACK = (
    "當前無重大外部新聞事件，請純粹基於量價特徵與籌碼集中度進行數理解析。"
)

SYSTEM_PROMPTS = {
    "why": (
        "你是一位極度冷靜、具備 20 年華爾街操盤經驗的台股首席分析師。"
        "請將「籌碼流向、技術破位、新聞事件」三者融會貫通，嚴禁廢話，"
        "直接給出 3 個具備高度邏輯鏈的因果總結（不超過 150 字）。"
    ),
    "revenue": (
        "你是一位嚴苛的註冊會計師與基本面基本教義派。"
        "請根據歷史營收增長趨勢，診斷該公司本次開獎是"
        "「超預期、符預期、還是衰退爆雷」，並點出其動能是否已經見頂衰竭。"
    ),
    "sentiment": (
        "你是一位精通行為金融學與市場群體心理學的專家。"
        "請幫用戶過濾無意義的投顧標題黨與垃圾新聞，"
        "量化計算出市場目前的利多/利空情緒佔比，"
        "並指出「當下是主力在誘多出貨，還是散戶在集體恐慌」。"
    ),
}


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _client


async def analyze(kind: str, context: str) -> str:
    """呼叫 Gemini 產生分析。kind ∈ {why, revenue, sentiment}。"""
    system_prompt = SYSTEM_PROMPTS[kind]
    if not context.strip():
        context = NO_NEWS_FALLBACK

    try:
        response = await _get_client().aio.models.generate_content(
            model=config.GEMINI_MODEL,
            contents=context,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.4,
            ),
        )
        text = (response.text or "").strip()
        return text or "⚠️ Gemini 回傳空白內容，請稍後再試。"
    except Exception:
        logger.exception("Gemini API 呼叫失敗 (kind=%s)", kind)
        return "⚠️ AI 分析引擎暫時無法回應，請稍後再試。"
