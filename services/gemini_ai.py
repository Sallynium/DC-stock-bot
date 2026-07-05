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


FILTER_SYSTEM_PROMPT = (
    "你是一位頂尖的基金經理人。使用者會提供一份已通過量化因子初選的台股候選清單，"
    "內含每一檔的籌碼、技術與基本面關鍵數據。"
    "請根據籌碼集中度、產業前景趨勢與技術面位階進行多維度綜合評估，"
    "精選出最具爆發力或最穩健的 3 檔「今日推薦股」（若候選不足 3 檔則全數分析）。"
    "嚴禁推薦清單以外的股票、嚴禁虛構清單中不存在的數據。"
    "每一檔輸出格式嚴格遵守：\n"
    "【股票代號 股票名稱】\n"
    "推薦指數：⭐⭐⭐⭐⭐（1~5 顆星）\n"
    "獲選核心理由：（從籌碼面、技術面、基本面各點出一個非選不可的關鍵數據）\n"
    "風險提示：（高手最看重風險，點出防守價位或潛在利空）\n"
    "全文控制在 900 字以內，嚴禁廢話。"
)


THEME_SYSTEM_PROMPT = (
    "你是一位頂尖的產業趨勢分析師。使用者會提供一份台股排行榜前十名清單，"
    "內含每一檔的代號、名稱、產業別與關鍵數據。"
    "請找出這十檔股票的共同產業族群性或概念題材，"
    "一句話點出當前市場資金正在集體湧入哪個主流題材，"
    "並簡短說明支撐這個推論的 2-3 個具體證據（引用清單中的個股與數據）。"
    "嚴禁虛構清單以外的資訊。全文控制在 400 字以內。"
)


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


async def pick_three(context: str) -> str:
    """基金經理人三強決選：從量化初篩候選清單中精選 3 檔 (模組 E)。

    使用 GEMINI_FILTER_MODEL (預設 gemini-2.5-pro)：
    多檔橫向比較的推理負載遠高於單股分析，值得用 Pro 級模型。
    """
    try:
        response = await _get_client().aio.models.generate_content(
            model=config.GEMINI_FILTER_MODEL,
            contents=context,
            config=types.GenerateContentConfig(
                system_instruction=FILTER_SYSTEM_PROMPT,
                temperature=0.4,
            ),
        )
        text = (response.text or "").strip()
        return text or "⚠️ Gemini 回傳空白內容，請稍後再試。"
    except Exception:
        logger.exception("Gemini 三強決選呼叫失敗")
        return "⚠️ AI 決選引擎暫時無法回應，請稍後再試。"


async def analyze_theme(context: str) -> str:
    """資金流向題材解析：找出排行榜十檔個股的共同產業族群性 (模組 F 按鈕用)。"""
    try:
        response = await _get_client().aio.models.generate_content(
            model=config.GEMINI_MODEL,
            contents=context,
            config=types.GenerateContentConfig(
                system_instruction=THEME_SYSTEM_PROMPT,
                temperature=0.4,
            ),
        )
        text = (response.text or "").strip()
        return text or "⚠️ Gemini 回傳空白內容，請稍後再試。"
    except Exception:
        logger.exception("Gemini 資金流向解析呼叫失敗")
        return "⚠️ AI 主題分析引擎暫時無法回應，請稍後再試。"
