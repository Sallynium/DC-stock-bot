"""Gemini AI 股評大師引擎 (PRD 模組 C：結構化 Prompt 注入工程)。

三大角色定位嚴格依規格書定義，並實作「數據空值安全閥」：
新聞/舆情 Context 缺失時自動替換為量價籌碼純數理解析指令，防止幻覺。
"""
from __future__ import annotations

import asyncio
import json
import logging

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

import config
from services.nl_screener import FACTORS

logger = logging.getLogger(__name__)

_client: genai.Client | None = None

# 對外 API 全部帶指數退避 (見 ARCHITECTURE.md 第 7 節慣例)：
# Gemini 5xx 一律視為暫時性尖峰；4xx 只有 429 (配額/流量突發限流) 視為暫時性，
# 其餘 4xx (如模型名稱錯誤) 重試也沒用，直接放棄。
GEMINI_MAX_RETRIES = 3
GEMINI_BASE_BACKOFF_SECONDS = 2.0

# 2026-08-26 生產環境事故：generate_content 原本沒有逾時，Google 端「高需求」
# 有時不是快速回 503，而是整個請求掛住不回應 (實測單次掛了 11 分鐘)。所有呼叫端
# 都在 Discord interaction 裡跑，webhook token 從互動建立起 15 分鐘後失效
# (Discord 平台硬限制)；掛太久會導致重試迴圈本身安全撐過去了，最後
# interaction.followup.send() 卻因 token 已過期而 401，使用者什麼都收不到。
# 加上逾時讓每次嘗試都能「快速失敗」轉入既有重試/退避邏輯，把最差情況
# (3 次嘗試 + 2 次退避) 壓在 3 分鐘內，對 15 分鐘的視窗留足安全邊際。
GEMINI_TIMEOUT_SECONDS = 60.0


def _is_transient_gemini_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError):  # 3.11+ 的 asyncio.TimeoutError 即此別名
        return True
    if isinstance(exc, genai_errors.ServerError):
        return True
    if isinstance(exc, genai_errors.ClientError):
        return getattr(exc, "code", None) == 429
    return False


def _describe_error(exc: Exception) -> str:
    """逾時的 str(exc) 通常是空字串，補上可讀訊息方便看 log 判斷原因。"""
    if isinstance(exc, TimeoutError):
        return f"逾時 {GEMINI_TIMEOUT_SECONDS:.0f}s 未回應"
    return str(exc)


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


def _filter_system_prompt(count: int) -> str:
    """基金經理人決選 prompt：/filter 固定 3 檔，/推薦 可指定 1-10 檔。"""
    return (
        "你是一位頂尖的基金經理人。使用者會提供一份已通過量化因子初選的台股候選清單，"
        "內含每一檔的籌碼、技術與基本面關鍵數據。"
        "請根據籌碼集中度、產業前景趨勢與技術面位階進行多維度綜合評估，"
        f"精選出最具爆發力或最穩健的 {count} 檔「今日推薦股」（若候選不足 {count} 檔則全數分析）。"
        "嚴禁推薦清單以外的股票、嚴禁虛構清單中不存在的數據。"
        "每一檔輸出格式嚴格遵守：\n"
        "【股票代號 股票名稱】\n"
        "推薦指數：⭐⭐⭐⭐⭐（1~5 顆星）\n"
        "獲選核心理由：（從籌碼面、技術面、基本面各點出一個非選不可的關鍵數據）\n"
        "風險提示：（高手最看重風險，點出防守價位或潛在利空）\n"
        f"全文控制在 {300 * count} 字以內，嚴禁廢話。"
    )


def _translation_system_prompt() -> str:
    """白話選股條件 → DSL 的翻譯 prompt (因子清單由 FACTORS 生成)。"""
    lines = [
        "你是台股量化選股條件翻譯器，把使用者的白話選股需求翻譯成 JSON 篩選指令。",
        "可用因子（factor 只能從下列名稱挑選）：",
    ]
    for name, spec in FACTORS.items():
        deep_tag = "（深度因子，僅驗證初篩前 30 檔）" if spec.layer == "deep" else ""
        lines.append(f"- {name}: {spec.description}{deep_tag}")
    lines += [
        "規則：",
        "1. 所有 filters 之間為 AND 關係，不支援 OR。",
        "2. value 一律輸出字串：數字因子填數字，ma_bullish 填 true/false，industry 填產業別名稱。",
        "3. 使用者提到「近 N 日 / 連 N 天」的法人買賣超時，設定 t86_days=N（1-5）。",
        "4. 台灣沒有的公開數據（如投顧買賣超、主力進出、隔日沖）嚴禁硬翻："
        "改用最接近的可用因子並在 unsupported 中說明原文條件與替代方式；"
        "完全無法替代就只寫進 unsupported、不要產生對應 filter。",
        "5. interpretation 用繁體中文一句話說明你對模糊語句的具體解讀"
        "（例如「最懸殊」= 外資與投信買賣超張數差距的絕對值最大）。",
        "6. sort 必填：從使用者需求推斷最主要的排序因子與方向。",
        "範例（模糊語句的標準解讀）：",
        '輸入「外資買超跟投信差距最懸殊的」→ {"filters": [], "sort": {"factor": '
        '"foreign_trust_gap_lots", "direction": "desc"}, "t86_days": 1, "interpretation": '
        '"把「最懸殊」解讀為外資與投信買賣超張數差距的絕對值最大", "unsupported": []}',
        '輸入「投信連3天默默吃貨的中小型股」→ {"filters": [{"factor": "trust_buy_streak", '
        '"op": ">=", "value": "3"}, {"factor": "market_cap", "op": "<", "value": "100"}], '
        '"sort": {"factor": "trust_net_lots", "direction": "desc"}, "t86_days": 3, '
        '"interpretation": "「默默吃貨」解讀為投信連續 3 日買超並以近 3 日買超張數排序；'
        '「中小型股」解讀為市值低於 100 億元", "unsupported": []}',
        '輸入「今天爆量上漲的」→ {"filters": [{"factor": "change_pct", "op": ">", "value": '
        '"3"}, {"factor": "volume_ratio_5d", "op": ">", "value": "2"}], "sort": {"factor": '
        '"volume_ratio_5d", "direction": "desc"}, "interpretation": "「爆量」解讀為成交量達 '
        '5 日均量 2 倍以上，「上漲」為漲幅逾 3%，以量比排序", "unsupported": []}',
        '輸入「主力隔日沖買最多的」→ {"filters": [], "sort": {"factor": "foreign_net_lots", '
        '"direction": "desc"}, "interpretation": "台灣無主力/隔日沖公開數據，'
        '改以外資單日買超最大近似", "unsupported": ["主力隔日沖買賣超：無此公開數據，'
        '已改用外資單日買超近似"]}',
        '輸入「便宜又會配息的」→ {"filters": [{"factor": "per", "op": "<", "value": "12"}, '
        '{"factor": "dividend_yield", "op": ">", "value": "5"}], "sort": {"factor": '
        '"dividend_yield", "direction": "desc"}, "interpretation": "「便宜」解讀為本益比'
        '低於 12 倍，「會配息」為現金殖利率高於 5%", "unsupported": []}',
    ]
    return "\n".join(lines)


def _screen_query_schema() -> types.Schema:
    """DSL 的 structured output schema：因子名以 enum 鎖死在白名單內。"""
    factor_enum = list(FACTORS)
    condition = types.Schema(
        type=types.Type.OBJECT,
        properties={
            "factor": types.Schema(type=types.Type.STRING, enum=factor_enum),
            "op": types.Schema(type=types.Type.STRING, enum=list((">", ">=", "<", "<=", "==", "!="))),
            "value": types.Schema(type=types.Type.STRING),
        },
        required=["factor", "op", "value"],
    )
    return types.Schema(
        type=types.Type.OBJECT,
        properties={
            "filters": types.Schema(type=types.Type.ARRAY, items=condition),
            "sort": types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "factor": types.Schema(type=types.Type.STRING, enum=factor_enum),
                    "direction": types.Schema(type=types.Type.STRING, enum=["desc", "asc"]),
                },
                required=["factor", "direction"],
            ),
            "t86_days": types.Schema(type=types.Type.INTEGER),
            "interpretation": types.Schema(type=types.Type.STRING),
            "unsupported": types.Schema(
                type=types.Type.ARRAY, items=types.Schema(type=types.Type.STRING)
            ),
        },
        required=["sort", "interpretation"],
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


async def _generate(
    model: str,
    system_instruction: str,
    context: str,
    *,
    log_label: str,
    fail_message: str,
) -> str:
    """共用的 Gemini 請求外殼：三個分析入口只差 model/prompt/錯誤文案。

    失敗一律回傳 ⚠️ 開頭訊息 (呼叫端以此判斷「不快取、可重試」)。
    5xx/429 等暫時性錯誤會指數退避重試，其餘錯誤直接放棄。
    """
    for attempt in range(GEMINI_MAX_RETRIES):
        try:
            response = await asyncio.wait_for(
                _get_client().aio.models.generate_content(
                    model=model,
                    contents=context,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.4,
                    ),
                ),
                timeout=GEMINI_TIMEOUT_SECONDS,
            )
            text = (response.text or "").strip()
            return text or "⚠️ Gemini 回傳空白內容，請稍後再試。"
        except Exception as exc:
            if _is_transient_gemini_error(exc) and attempt < GEMINI_MAX_RETRIES - 1:
                sleep_for = GEMINI_BASE_BACKOFF_SECONDS * (2**attempt)
                logger.warning(
                    "%s 暫時性錯誤 (%s)，%.1fs 後重試", log_label, _describe_error(exc), sleep_for
                )
                await asyncio.sleep(sleep_for)
                continue
            logger.exception("%s 呼叫失敗", log_label)
            return fail_message


async def analyze(kind: str, context: str) -> str:
    """呼叫 Gemini 產生分析。kind ∈ {why, revenue, sentiment}。"""
    if not context.strip():
        context = NO_NEWS_FALLBACK
    return await _generate(
        config.GEMINI_MODEL,
        SYSTEM_PROMPTS[kind],
        context,
        log_label=f"Gemini API (kind={kind})",
        fail_message="⚠️ AI 分析引擎暫時無法回應，請稍後再試。",
    )


async def pick_top(context: str, count: int) -> str:
    """基金經理人決選：從量化篩選候選清單中精選 count 檔 (模組 E / G)。

    使用 GEMINI_FILTER_MODEL (預設 gemini-flash-latest，滾動別名避免釘死版本
    被下架)：多檔橫向比較的推理負載較重，原設計想用 Pro 級模型，但免費方案的
    gemini-2.5-pro 配額為 0 (需開通 Cloud Billing)，故先預設 flash 別名；
    已開通計費可用 GEMINI_FILTER_MODEL 環境變數指回 gemini-2.5-pro 或
    gemini-pro-latest。
    """
    return await _generate(
        config.GEMINI_FILTER_MODEL,
        _filter_system_prompt(count),
        context,
        log_label="Gemini 決選",
        fail_message="⚠️ AI 決選引擎暫時無法回應，請稍後再試。",
    )


async def pick_three(context: str) -> str:
    """三強決選 (/filter 沿用的固定 3 檔入口)。"""
    return await pick_top(context, 3)


async def translate_screen_query(text: str) -> dict | None:
    """白話選股條件 → DSL dict (模組 G 第 1 段)。失敗回 None。

    structured output：response_schema 的因子 enum 鎖死白名單，
    Gemini 無法產出白名單以外的因子；用 flash 級即可 (schema 已強約束)。
    5xx/429 等暫時性錯誤會指數退避重試，其餘錯誤直接放棄。
    """
    for attempt in range(GEMINI_MAX_RETRIES):
        try:
            response = await asyncio.wait_for(
                _get_client().aio.models.generate_content(
                    model=config.GEMINI_MODEL,
                    contents=text,
                    config=types.GenerateContentConfig(
                        system_instruction=_translation_system_prompt(),
                        temperature=0.0,
                        response_mime_type="application/json",
                        response_schema=_screen_query_schema(),
                    ),
                ),
                timeout=GEMINI_TIMEOUT_SECONDS,
            )
            raw = json.loads(response.text or "")
            # 記錄「原文 → DSL」供 prompt 調校：翻歪的句子撈出來就是新的 few-shot 素材
            logger.info("選股條件翻譯：%r → %s", text, json.dumps(raw, ensure_ascii=False))
            return raw
        except Exception as exc:
            if _is_transient_gemini_error(exc) and attempt < GEMINI_MAX_RETRIES - 1:
                sleep_for = GEMINI_BASE_BACKOFF_SECONDS * (2**attempt)
                logger.warning(
                    "Gemini 選股條件翻譯暫時性錯誤 (%s)，%.1fs 後重試",
                    _describe_error(exc), sleep_for,
                )
                await asyncio.sleep(sleep_for)
                continue
            logger.exception("Gemini 選股條件翻譯失敗 (原文：%r)", text)
            return None


async def analyze_theme(context: str) -> str:
    """資金流向題材解析：找出排行榜十檔個股的共同產業族群性 (模組 F 按鈕用)。

    輸入為已標注產業別的固定 10 檔結構化清單，屬歸納式摘要而非多因子
    決選，flash 級模型即可勝任 (對照 pick_three 用 Pro 的理由)。
    """
    return await _generate(
        config.GEMINI_MODEL,
        THEME_SYSTEM_PROMPT,
        context,
        log_label="Gemini 資金流向解析",
        fail_message="⚠️ AI 主題分析引擎暫時無法回應，請稍後再試。",
    )


MORNING_BRIEF_SYSTEM_PROMPT = (
    "你是一位總體經濟與台股開盤策略分析師。使用者會提供美股三大指數收盤、"
    "台積電 ADR 表現、台股夜盤（加權指期）收盤數據，以及相關財經新聞摘要。"
    "請用 2-3 句話，摘要這些數據對「今日台股開盤」可能的影響方向與程度，"
    "語氣中性、避免武斷預測漲跌，只做數據面的合理推論。"
    "若某項數據標記為「暫無法取得」，不得虛構該項數值，僅依現有數據推論。"
    "全文控制在 200 字以內。"
)


async def morning_brief(context: str) -> str:
    """晨間簡報摘要：綜合美股/夜盤/新聞數據，摘要對今日台股開盤的影響 (模組 I)。

    輸入為已組裝的結構化文字區塊 (美股指數/ADR/期貨/新聞)，屬歸納式摘要，
    flash 級模型即可勝任 (對照 analyze_theme 的理由)。
    """
    return await _generate(
        config.GEMINI_MODEL,
        MORNING_BRIEF_SYSTEM_PROMPT,
        context,
        log_label="Gemini 晨間簡報摘要",
        fail_message="⚠️ AI 晨間摘要引擎暫時無法回應，請稍後再試。",
    )
