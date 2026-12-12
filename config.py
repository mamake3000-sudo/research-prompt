"""Research Prompt Hub v2.2.1 — 共通設定・定数・スキーマ・プリセット定義."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

APP_VERSION = "2.2.1"
APP_TITLE = "Research Prompt Hub v2.2.1（DB統合 調査意思決定＆メタ指令書・レポート資産庫）"
JST = timezone(timedelta(hours=9))

# ハブ・スプレッドシート全8シート名（00_Setup_HubSheet.gs v2.0.1 完全準拠）
SHEET_NAMES: Dict[str, str] = {
    "registry": "00_DB_Registry",
    "topics": "01_Hot_Topics",
    "snapshot": "02_DB_Index_Snapshot",
    "categories": "03_Category_Master",
    "templates": "04_Prompt_Templates",
    "history": "05_Generation_History",
    "regions": "06_Region_Master",
    "external": "07_External_Sources",
    "assets": "08_Report_Asset_Ledger",
}

# 各シートの厳密な物理カラム定義（00_Setup_HubSheet.gs v2.0.1 と1対1一致）
SHEET_COLUMNS: Dict[str, List[str]] = {
    "registry": [
        "db_id", "db_name", "db_type", "spreadsheet_id", "target_sheets",
        "header_row", "col_map_json", "status_saved_values", "status_exclude_values",
        "lookback_days", "default_notebook_prefix", "is_active",
        "last_sync_at", "last_sync_status", "last_sync_message",
    ],
    "topics": [
        "topic_id", "detected_date", "origin_type", "persona",
        "category_l1", "category_l2", "region_scope", "title",
        "summary", "why_now", "suggested_angle", "matched_doc_ids",
        "matched_macro_codes", "trigger_source_urls", "priority_score", "status",
        "total_score_100", "score_breakdown_json", "alert_subtype",
        "alert_direction", "is_gap_alert", "counterpart_series_ids",
        "interpretation_pitfalls", "matched_watch_history_id",
    ],
    "snapshot": [
        "snapshot_id", "db_id", "source_sheet", "doc_or_series_id",
        "title", "category_tags", "region_tags", "published_date",
        "access_tier", "notebook_name", "drive_url", "source_url",
        "raw_sync_status", "key_metrics_note", "is_pinned_core", "synced_at",
        "counterpart_refs", "pitfall_or_anchor_note",
    ],
    "categories": [
        "cat_id", "category_l1", "category_l2", "angle_options",
        "default_persona", "priority_db_ids", "priority_notebooks",
        "priority_macro_codes", "routing_keywords", "region_filter_recommended",
        "sort_order", "is_active", "cross_category_ids", "counter_check_keywords",
    ],
    "templates": [
        "template_id", "template_name", "target_tool", "persona",
        "depth_level", "role_instruction", "research_scope_block",
        "output_sections_md", "fallback_url_rule", "default_guardrail_ids",
        "is_active",
    ],
    "history": [
        "history_id", "created_at", "base_date", "source_topic_id",
        "parent_history_id", "persona", "target_tool", "depth_level",
        "category_l1", "category_l2", "region_path", "theme_title",
        "selected_sources_json", "generated_prompt", "notebook_preload_urls",
        "report_doc_url", "next_review_date", "memo",
        "output_kind", "watch_series_ids", "watch_keywords",
    ],
    "regions": [
        "region_id", "region_l1_area", "region_l2_pref", "region_l3_district",
        "major_cities", "key_industries", "regional_stat_keywords",
        "sort_order", "is_active",
    ],
    "external": [
        "ext_id", "source_name", "source_type", "endpoint_or_sheet_id",
        "sub_sheet_or_filter", "target_persona", "max_items_per_run",
        "is_active", "last_fetch_at", "last_fetch_status", "last_error_msg",
        "source_group",
    ],
    "assets": [
        "report_id", "series_key", "revision_no", "parent_report_id",
        "source_history_id", "created_at", "as_of_date", "report_title",
        "category_l1", "category_l2", "region_path", "persona",
        "depth_level", "target_tool", "key_issues", "executive_summary",
        "used_sources_json", "diff_from_prev", "final_prompt_text",
        "report_doc_url", "status", "next_review_date", "tags",
    ],
}

# v2.2.0: 08_Report_Asset_Ledger ステータス定義・レポートアーカイブ先フォルダID
ASSET_STATUS_OPTIONS: List[str] = ["ACTIVE", "SUPERSEDED", "ARCHIVED"]
DEFAULT_REPORT_ARCHIVE_FOLDER_ID: str = "1aYnio8-cCH8zm_SWTajmrEEKb1X0kVK6"

# 3層スコープ＆参照推奨上限（basic_design_v2.0.1.md Section 5.1 / A-3）
LIMITS: Dict[str, int] = {
    "MAX_NOTEBOOKS_RECOMMENDED": 3,
    "MAX_NOTEBOOKS_PER_TURN": 3,
    "LAYER1_CORE_MAX": 5,
    "LAYER2_CROSS_MAX": 10,
    "LAYER3_COUNTER_MAX": 5,
    "MAX_MACRO_SERIES_RECOMMENDED": 10,
    "COMPACT_TARGET_MAX_CHARS": 6000,
    "HISTORY_CELL_MAX_CHARS": 48000,
    "CACHE_TTL_SECONDS": 300,
    "TOPIC_SELECTOR_TOP_N": 12,
}

# 3段階参照ティア表示定義
ACCESS_TIER_META: Dict[str, Dict[str, str]] = {
    "NOTEBOOK_READY": {"badge": "[NB登録済]", "emoji": "🟢", "desc": "NotebookLM登録済（最優先精読）"},
    "DRIVE_ONLY": {"badge": "[Driveのみ]", "emoji": "🔵", "desc": "Drive保存済・Notebook未登録"},
    "WEB_URL_FALLBACK": {"badge": "[未同期・URL直参照]", "emoji": "🟠", "desc": "台帳登録済・原資料URL直接参照"},
}

# シグナル系統表示定義
ORIGIN_TYPE_LABELS: Dict[str, str] = {
    "STAT_ALERT": "📊 統計異常アラート",
    "UPCOMING_EVENT": "📅 公表カレンダー先回り",
    "MARKET_SIGNAL_ALERT": "📈 株式6手法アラート",
    "GAP_ALERT": "⚡ 逆張りギャップ検知",
    "DB_NEW_ARRIVAL": "📚 保有DB新着資料",
    "EXT_TREND": "🌐 広域トレンド",
    "AUTO_DAILY": "🤖 日次自動収集",
    "ON_DEMAND": "💡 オンデマンド",
    "MANUAL": "✍️ 手動登録",
}

ALERT_DIRECTION_LABELS: Dict[str, str] = {
    "RISK_UP": "🔴 悪化警戒",
    "IMPROVE": "🟢 好転・改善",
    "CONFLICT": "🟣 手法衝突/Veto",
    "NEUTRAL": "⚪ 中立/情報",
}

PERSONA_OPTIONS: Dict[str, str] = {
    "BANK_MANAGER": "銀行支店長（地域中小企業・面談・行員指導）",
    "INVESTOR": "個人投資家（マクロ局面・市場需給・PFリスク）",
    "HYBRID": "ハイブリッド（実体経済 × 資本市場）",
}

DEPTH_OPTIONS: Dict[str, str] = {
    "LV1": "Lv.1（速報要点・5分読了）",
    "LV2": "Lv.2（標準実務ブリーフ）",
    "LV3": "Lv.3（深掘り構造分析レポート）",
    "LV4": "Lv.4（網羅的調査＋徹底レッドチーム反証）",
}

TARGET_ENV_OPTIONS: Dict[str, str] = {
    "DEEP_RESEARCH": "Deep Research / Geminiチャット用（Web最新補完＋DB横断）",
    "NOTEBOOK_LM": "NotebookLM精読用（登録済ソース精査＋Tier 3事前投入URL別枠）",
    "STEPWISE_3STAGE": "分割精読 → 統合合成リレー（3段階連続プロンプト設計）",
}

META_MODE_OPTIONS: Dict[str, str] = {
    "META_DIALOGUE": "壁打ち精緻化モード（推奨：AIが重点仮説・資料選定を逆提案→承認後確定）",
    "META_INSTANT": "即時起案モード（1回で完成版調査プロンプト＋自己監査を出力）",
}

VERBOSITY_OPTIONS: Dict[str, str] = {
    "STANDARD": "標準凝縮（推奨：3,000〜6,000文字目安・指示希薄化防止）",
    "DETAILED": "詳細フル展開（全URL・補足メモ・解釈注意点を完全展開）",
}

# シーン別ワンクリック・プリセット4種（basic_design_v2.0.1.md Section 7.2）
SCENE_PRESETS: Dict[str, Dict[str, Any]] = {
    "morning_radar": {
        "label": "☀️ 朝の5分トレンド点検",
        "desc": "未決定モード強調＋ハイブリッド視点＋種別A『本日の調査テーマ選定指令書』を即時出力",
        "persona": "HYBRID",
        "depth_level": "LV2",
        "target_tool": "DEEP_RESEARCH",
        "meta_mode": "META_DIALOGUE",
        "verbosity": "STANDARD",
        "region_on": False,
        "trigger_topic_selector": True,
    },
    "branch_brief": {
        "label": "🏦 経営者面談・支店指導ブリーフ",
        "desc": "銀行支店長視点＋Lv.3＋地域3階層ON＋壁打ちモード＋公庫/日銀コア重視",
        "persona": "BANK_MANAGER",
        "depth_level": "LV3",
        "target_tool": "DEEP_RESEARCH",
        "meta_mode": "META_DIALOGUE",
        "verbosity": "STANDARD",
        "region_on": True,
        "trigger_topic_selector": False,
    },
    "market_risk": {
        "label": "📈 市場・PFリスク深掘り",
        "desc": "個人投資家視点＋Lv.3＋統計異常/株式6手法コア＋レッドチーム＆手法衝突強化",
        "persona": "INVESTOR",
        "depth_level": "LV3",
        "target_tool": "DEEP_RESEARCH",
        "meta_mode": "META_DIALOGUE",
        "verbosity": "STANDARD",
        "region_on": False,
        "trigger_topic_selector": False,
    },
    "weekend_deep": {
        "label": "🔬 週末クロス領域・徹底調査",
        "desc": "ハイブリッド＋Lv.4＋3層スコープ広域拡張＋分割精読リレー＋自己監査強化",
        "persona": "HYBRID",
        "depth_level": "LV4",
        "target_tool": "STEPWISE_3STAGE",
        "meta_mode": "META_DIALOGUE",
        "verbosity": "STANDARD",
        "region_on": True,
        "trigger_topic_selector": False,
    },
}

# v2.1.0: 頻出地域ワンクリック・クイックプリセット（直感的階層選択用）
QUICK_REGION_PRESETS: List[Dict[str, Any]] = [
    {"id": "ALL", "label": "🗾 全国（指定なし）", "use_region": False, "l1": "全国", "l2": "全国", "l3": "全国"},
    {"id": "ENSHU", "label": "🏭 静岡県・西部（遠州）", "use_region": True, "l1": "中部", "l2": "静岡県", "l3": "西部（遠州）"},
    {"id": "SHIZUOKA", "label": "🗻 静岡県（全県）", "use_region": True, "l1": "中部", "l2": "静岡県", "l3": "全県"},
    {"id": "CHUBU", "label": "🚅 中部・東海圏", "use_region": True, "l1": "中部", "l2": "地方全体", "l3": "地方全体"},
    {"id": "CUSTOM", "label": "📍 その他地域を3階層から選択…", "use_region": True, "l1": None, "l2": None, "l3": None},
]

# S-5: 実在24冊 NotebookLM 正式 displayName 解決マップ（01_Config.gs と同期）
REAL_NOTEBOOK_NAME_MAP: Dict[str, str] = {
    "01_金融政策・景気見通し・政策検証": "日銀_01_金融政策・景気見通し・政策検証",
    "02_金融システム・考査・金融高度化・決済": "日銀_02_金融システム・考査・金融高度化・決済",
    "03_マクロ統計・景況調査": "日銀_03_マクロ統計・景況調査",
    "04_調査研究・専門論文": "日銀_04_調査研究・専門論文",
    "05_幹部講演・記者会見": "日銀_05_幹部講演・記者会見",
    "06_市場調節・金融市場動向・日銀業務財務": "日銀_06_市場調節・金融市場動向・日銀業務財務",
    "日銀_01": "日銀_01_金融政策・景気見通し・政策検証",
    "日銀_02": "日銀_02_金融システム・考査・金融高度化・決済",
    "日銀_03": "日銀_03_マクロ統計・景況調査",
    "日銀_04": "日銀_04_調査研究・専門論文",
    "日銀_05": "日銀_05_幹部講演・記者会見",
    "日銀_06": "日銀_06_市場調節・金融市場動向・日銀業務財務",
    "01_公庫_ディスクロージャー＆広報誌": "公庫_01_ディスクロージャー＆広報誌",
    "02_中小企業_景況動向＆マクロ統計データ": "公庫_02_中小企業_景況動向＆マクロ統計データ",
    "03_中小企業_総合研究所・学術論文＆専門研究": "公庫_03_中小企業_総合研究所・学術論文＆専門研究",
    "04_中小企業_創業・経営課題・テーマ別実態調査": "公庫_04_中小企業_創業・経営課題・テーマ別実態調査",
    "05_中小企業_事業承継・施策経営情報": "公庫_05_中小企業_事業承継・施策経営情報",
    "06_農林水産事業・食農ビジネス": "公庫_06_農林水産事業・食農ビジネス",
    "公庫_01": "公庫_01_ディスクロージャー＆広報誌",
    "公庫_02": "公庫_02_中小企業_景況動向＆マクロ統計データ",
    "公庫_03": "公庫_03_中小企業_総合研究所・学術論文＆専門研究",
    "公庫_04": "公庫_04_中小企業_創業・経営課題・テーマ別実態調査",
    "公庫_05": "公庫_05_中小企業_事業承継・施策経営情報",
    "公庫_06": "公庫_06_農林水産事業・食農ビジネス",
    "01_マクロ白書・世界情勢": "海外_01_マクロ白書＆グローバル情勢",
    "02_進出日系企業実態調査・統計": "海外_02_進出日系企業実態調査・統計",
    "03_国・地域別情報・制度・産業通商規制": "海外_03_国・地域別情報・制度・産業通商規制",
    "04_テーマ別調査": "海外_04_テーマ別調査",
    "05_地域分析レポート（現地知見）": "海外_05_地域分析レポート（現地知見）",
    "06_海外安全・リスク管理・官民連携": "海外_06_海外安全・リスク管理・官民連携",
    "海外_01": "海外_01_マクロ白書＆グローバル情勢",
    "海外_02": "海外_02_進出日系企業実態調査・統計",
    "海外_03": "海外_03_国・地域別情報・制度・産業通商規制",
    "海外_04": "海外_04_テーマ別調査",
    "海外_05": "海外_05_地域分析レポート（現地知見）",
    "海外_06": "海外_06_海外安全・リスク管理・官民連携",
    "01_マクロ経済・世界情勢・国際通商": "国際経済_マクロ経済＆国際通商",
    "02_産業・デジタル・AI・科学技術": "国際経済_デジタル・AI＆先端技術",
    "03_税制・国際金融・企業統治": "国際経済_税制・金融＆企業統治",
    "04_雇用・労働市場・人的資本": "国際経済_雇用・労働＆人的資本",
    "05_気候変動・環境・エネルギー・GX": "国際経済_気候変動・GX＆環境",
    "06_中小企業・地域開発・公共政策": "国際経済_中小企業＆地域開発",
    "国際経済_01": "国際経済_マクロ経済＆国際通商",
    "国際経済_02": "国際経済_デジタル・AI＆先端技術",
    "国際経済_03": "国際経済_税制・金融＆企業統治",
    "国際経済_04": "国際経済_雇用・労働＆人的資本",
    "国際経済_05": "国際経済_気候変動・GX＆環境",
    "国際経済_06": "国際経済_中小企業＆地域開発",
}

# v2.1.0: 保有実在24冊 NotebookLM 4系統階層グループ定義（マトリクス選択UI用）
NOTEBOOK_GROUPS: Dict[str, List[str]] = {
    "🏛️ 日本銀行 (6冊)": [
        "日銀_01_金融政策・景気見通し・政策検証",
        "日銀_02_金融システム・考査・金融高度化・決済",
        "日銀_03_マクロ統計・景況調査",
        "日銀_04_調査研究・専門論文",
        "日銀_05_幹部講演・記者会見",
        "日銀_06_市場調節・金融市場動向・日銀業務財務",
    ],
    "🏦 日本政策金融公庫 (6冊)": [
        "公庫_01_ディスクロージャー＆広報誌",
        "公庫_02_中小企業_景況動向＆マクロ統計データ",
        "公庫_03_中小企業_総合研究所・学術論文＆専門研究",
        "公庫_04_中小企業_創業・経営課題・テーマ別実態調査",
        "公庫_05_中小企業_事業承継・施策経営情報",
        "公庫_06_農林水産事業・食農ビジネス",
    ],
    "🌐 海外情報・外務省/JETRO (6冊)": [
        "海外_01_マクロ白書＆グローバル情勢",
        "海外_02_進出日系企業実態調査・統計",
        "海外_03_国・地域別情報・制度・産業通商規制",
        "海外_04_テーマ別調査",
        "海外_05_地域分析レポート（現地知見）",
        "海外_06_海外安全・リスク管理・官民連携",
    ],
    "📊 国際経済・OECD等 (6冊)": [
        "国際経済_マクロ経済＆国際通商",
        "国際経済_デジタル・AI＆先端技術",
        "国際経済_税制・金融＆企業統治",
        "国際経済_雇用・労働＆人的資本",
        "国際経済_気候変動・GX＆環境",
        "国際経済_中小企業＆地域開発",
    ],
}

# 保有実在24冊 NotebookLM 正式 displayName マスタ一覧（キャップ解除・自由選択用）
ALL_REAL_NOTEBOOKS: List[str] = [
    nb for group_list in NOTEBOOK_GROUPS.values() for nb in group_list
]

# 視点別非破壊ソートブースト用キーワード（+10点）
PERSONA_BOOST_KEYWORDS: Dict[str, List[str]] = {
    "BANK_MANAGER": [
        "公庫", "中小企業", "資金繰り", "価格転嫁", "賃上げ", "人手不足",
        "事業承継", "地域経済", "さくらレポート", "倒産", "静岡", "浜松", "遠州",
    ],
    "INVESTOR": [
        "日銀", "FRB", "FOMC", "信用スプレッド", "HY", "為替", "ドル円",
        "金利", "株式6手法", "Veto", "セクター", "VIX", "PBR", "半導体", "S&P500",
    ],
    "HYBRID": [
        "逆張りギャップ", "サプライズ", "符号反転", "関税", "インフレ",
        "実質賃金", "設備投資", "自動車", "AI", "金利",
    ],
}

CONFIDENTIALITY_NOTICE = (
    "🔒 **入力ガバナンス注意**：個別取引先の社名・非公開財務数値・個人情報は入力せず、"
    "業種・規模（例：年商10億円規模の自動車部品製造業）へ一般化して入力してください。"
)


def now_jst() -> datetime:
    """現在のJST日時を返す."""
    return datetime.now(JST)


def today_jst_str() -> str:
    """本日のJST日付文字列（YYYY-MM-DD）を返す."""
    return now_jst().strftime("%Y-%m-%d")


def normalize_notebook_name(raw_name: str) -> str:
    """短縮コードや元シート名を実在24冊 NotebookLM 正式 displayName へ正規化する."""
    s = str(raw_name or "").strip()
    if not s:
        return ""
    if s in REAL_NOTEBOOK_NAME_MAP:
        return REAL_NOTEBOOK_NAME_MAP[s]
    for k, v in REAL_NOTEBOOK_NAME_MAP.items():
        if s == v:
            return v
        if len(k) >= 4 and k in s:
            return v
    return s


def parse_csv_tokens(val: Any) -> List[str]:
    """カンマ・読点区切り文字列を重複なしのリストへ分割する."""
    if val is None:
        return []
    raw = str(val).replace("、", ",")
    seen = set()
    out: List[str] = []
    for tok in raw.split(","):
        t = tok.strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def to_bool(val: Any) -> bool:
    """スプレッドシートの真偽値セルを安全に bool へ変換する."""
    if isinstance(val, bool):
        return val
    return str(val or "").strip().upper() in {"TRUE", "1", "YES", "ON"}


def safe_int(val: Any, default: int = 0) -> int:
    """安全に int へ変換する."""
    try:
        if val is None or str(val).strip() == "":
            return default
        return int(float(str(val).replace(",", "").strip()))
    except (ValueError, TypeError):
        return default
