"""AI出力末尾の資産メタJSONブロック（RESEARCH_PROMPT_HUB_ASSET_V1）抽出・正規化パーサー."""

from __future__ import annotations

from datetime import datetime
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from config import (
    DEPTH_OPTIONS,
    LIMITS,
    PERSONA_OPTIONS,
    TARGET_ENV_OPTIONS,
    parse_csv_tokens,
    safe_int,
    today_jst_str,
)

ASSET_BLOCK_MARKER = "// === RESEARCH_PROMPT_HUB_ASSET_V1 ==="

ASSET_OUTPUT_INSTRUCTION_BLOCK = f"""## 資産庫登録用メタJSONブロック出力ルール（v2.2.0・1ペースト登録対応）
最終レポート（または確定版調査プロンプト）の出力末尾に、必ず以下のマーカー行に続けて **1つの ```json コードブロック** を出力すること（Research Prompt Hub タブ4へ1ペーストで自動登録するため）：

{ASSET_BLOCK_MARKER}
```json
{{
  "report_title": "レポート件名（具体的・簡潔に）",
  "as_of_date": "YYYY-MM-DD",
  "category_l1": "大分類名",
  "category_l2": "中分類名",
  "region_path": "全国 または 地方/都道府県/地区",
  "persona": "BANK_MANAGER | INVESTOR | HYBRID",
  "depth_level": "LV1 | LV2 | LV3 | LV4",
  "target_tool": "DEEP_RESEARCH | NOTEBOOK_LM | STEPWISE_3STAGE",
  "key_issues": ["主要論点1", "主要論点2", "主要論点3"],
  "executive_summary": "結論サマリー（3〜5行・定量数値と実務/投資アクションを含む）",
  "used_sources": {{
    "notebooks": ["参照したNotebookLM正式名"],
    "doc_ids": ["参照したsnapshot_idまたは資料名"],
    "macro_ids": ["参照したSeries_ID"],
    "web_urls": ["一次情報URL（推測URL禁止・実測のみ）"]
  }},
  "diff_from_prev": "前回レポートからの主な変化点（初回作成時は空文字）",
  "final_prompt_text": "今回確定・実行した最終調査プロンプト全文",
  "next_review_date": "YYYY-MM-DD（次回定点見直し推奨日）",
  "tags": ["タグ1", "タグ2"]
}}
```
- JSON内は厳密なダブルクォート・末尾カンマなしとし、改行は `\\n` でエスケープすること。"""

_PERSONA_ALIASES: Dict[str, str] = {
    "BANK_MANAGER": "BANK_MANAGER",
    "BANK": "BANK_MANAGER",
    "銀行支店長": "BANK_MANAGER",
    "支店長": "BANK_MANAGER",
    "INVESTOR": "INVESTOR",
    "個人投資家": "INVESTOR",
    "投資家": "INVESTOR",
    "HYBRID": "HYBRID",
    "BOTH": "HYBRID",
    "ハイブリッド": "HYBRID",
}

_DEPTH_ALIASES: Dict[str, str] = {
    "LV1": "LV1",
    "LV.1": "LV1",
    "1": "LV1",
    "LV2": "LV2",
    "LV.2": "LV2",
    "2": "LV2",
    "LV3": "LV3",
    "LV.3": "LV3",
    "3": "LV3",
    "LV4": "LV4",
    "LV.4": "LV4",
    "4": "LV4",
}

_TOOL_ALIASES: Dict[str, str] = {
    "DEEP_RESEARCH": "DEEP_RESEARCH",
    "DEEPRESEARCH": "DEEP_RESEARCH",
    "DEEP RESEARCH": "DEEP_RESEARCH",
    "GEMINI": "DEEP_RESEARCH",
    "NOTEBOOK_LM": "NOTEBOOK_LM",
    "NOTEBOOKLM": "NOTEBOOK_LM",
    "NOTEBOOK LM": "NOTEBOOK_LM",
    "STEPWISE_3STAGE": "STEPWISE_3STAGE",
    "STEPWISE": "STEPWISE_3STAGE",
    "3STAGE": "STEPWISE_3STAGE",
    "RELAY": "STEPWISE_3STAGE",
}

_CODE_BLOCK_RE = re.compile(r"```(?:json|JSON)?\s*([\s\S]*?)\s*```", re.MULTILINE)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _extract_balanced_json_object(text: str) -> Optional[str]:
    """テキスト内の最初の `{` から対応する `}` までを文字列リテラルを考慮して抽出する."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : idx + 1]
    return None


def _find_all_marker_positions(text: str) -> List[int]:
    """テキスト内の ASSET_BLOCK_MARKER の全出現位置を昇順で返す."""
    positions: List[int] = []
    start = 0
    marker_len = len(ASSET_BLOCK_MARKER)
    while True:
        pos = text.find(ASSET_BLOCK_MARKER, start)
        if pos < 0:
            break
        positions.append(pos)
        start = pos + marker_len
    return positions


def _extract_candidate_json(raw_text: str) -> Tuple[Optional[str], bool]:
    """貼り付けテキストからJSON文字列候補を抽出する. (json_str, used_marker)

    v2.2.1 (S-1): マーカー全出現位置を末尾から逆順走査し、直後から
    `_extract_balanced_json_object()` で有効なJSONオブジェクト（dict）が抽出できる
    最後のマーカーを最優先採用する（コードフェンス内の ``` 途中切断を根絶）。
    """
    text = str(raw_text or "").lstrip("\ufeff").strip()
    if not text:
        return None, False

    # 1. マーカー優先検索（全出現位置を末尾から逆順走査し、有効JSONが取れる最後のマーカーを採用）
    marker_positions = _find_all_marker_positions(text)
    if marker_positions:
        fallback_cand: Optional[str] = None
        for pos in reversed(marker_positions):
            tail = text[pos + len(ASSET_BLOCK_MARKER) :]
            obj = _extract_balanced_json_object(tail)
            if obj:
                parsed, err = _loads_json_relaxed(obj)
                if err is None and isinstance(parsed, dict):
                    return obj.strip(), True
                if fallback_cand is None:
                    fallback_cand = obj.strip()
        # マーカーがJSON文字列値内（例: final_prompt_text）にのみ含まれていた場合は全体から有効JSONを探索
        whole_obj = _extract_balanced_json_object(text)
        if whole_obj:
            parsed_w, err_w = _loads_json_relaxed(whole_obj)
            if err_w is None and isinstance(parsed_w, dict):
                return whole_obj.strip(), False
        if fallback_cand is not None:
            return fallback_cand, True
        return None, True

    # 2. マーカーなし: _extract_balanced_json_object() を優先試行（コードフェンス途中切断防止）
    first_obj = _extract_balanced_json_object(text)
    if first_obj:
        parsed, err = _loads_json_relaxed(first_obj)
        if err is None and isinstance(parsed, dict):
            return first_obj.strip(), False

    scan_pos = text.find("{")
    while scan_pos >= 0:
        cand = _extract_balanced_json_object(text[scan_pos:])
        if cand:
            parsed, err = _loads_json_relaxed(cand)
            if err is None and isinstance(parsed, dict):
                return cand.strip(), False
        scan_pos = text.find("{", scan_pos + 1)

    # 3. 構文エラー報告用フォールバック
    if first_obj:
        return first_obj.strip(), False

    blocks = _CODE_BLOCK_RE.findall(text)
    for blk in reversed(blocks):
        cand = blk.strip()
        if cand.startswith("{"):
            return cand, False

    return None, False


_OUTER_FENCE_RE = re.compile(
    r"^(`{3,})(?:markdown|md|text)?[ \t]*\r?\n([\s\S]*?)\r?\n\1[ \t]*$",
    re.IGNORECASE,
)


def extract_markdown_body_before_marker(raw_text: str) -> str:
    """v2.2.1 (A-U1): マーカー直前の実質レポート本文をコードフェンス除去して安全抽出する."""
    text = str(raw_text or "").lstrip("\ufeff")
    if not text.strip():
        return ""

    marker_positions = _find_all_marker_positions(text)
    if not marker_positions:
        return ""

    target_pos: Optional[int] = None
    for pos in reversed(marker_positions):
        tail = text[pos + len(ASSET_BLOCK_MARKER) :]
        obj = _extract_balanced_json_object(tail)
        if obj:
            parsed, err = _loads_json_relaxed(obj)
            if err is None and isinstance(parsed, dict):
                target_pos = pos
                break
    if target_pos is None:
        # マーカー直後に有効JSONがない場合（JSON文字列内のマーカーのみ等）は本文分離を行わない
        return ""

    body = text[:target_pos].strip()
    if not body:
        return ""

    # 外側のコードフェンス（```markdown ... ``` 等）で全体が包まれている場合は除去
    m = _OUTER_FENCE_RE.match(body)
    if m:
        body = m.group(2).strip()

    return body


def _loads_json_relaxed(json_str: str) -> Tuple[Optional[Any], Optional[str]]:
    """厳密JSONパースを試み、末尾カンマ等の軽微な構文ゆらぎも安全に救済する."""
    try:
        return json.loads(json_str), None
    except json.JSONDecodeError as first_err:
        cleaned = _TRAILING_COMMA_RE.sub(r"\1", json_str)
        try:
            return json.loads(cleaned), None
        except json.JSONDecodeError:
            return None, (
                f"JSON構文エラー（行 {first_err.lineno}, 列 {first_err.colno}）: {first_err.msg}。"
                "ダブルクォート・改行のエスケープ（\\n）・閉じ括弧を確認してください。"
            )


def _normalize_enum(
    raw_val: Any,
    valid_options: Dict[str, str],
    aliases: Dict[str, str],
    default_val: str,
    field_label: str,
    warnings: List[str],
) -> str:
    s = str(raw_val or "").strip()
    if not s:
        return default_val
    upper = s.upper()
    if upper in valid_options:
        return upper
    if upper in aliases:
        return aliases[upper]
    if s in aliases:
        return aliases[s]
    # 部分一致（日本語ラベルや小文字表記 "lv3" 等が入った場合も含め正規化: A-B3）
    for alias_k, target_v in aliases.items():
        if len(alias_k) >= 2 and (alias_k in upper or alias_k in s):
            return target_v
    warnings.append(
        f"{field_label} の値 `{s}` が既定選択肢に一致しないため `{default_val}` へ正規化しました。"
    )
    return default_val


def _normalize_key_issues(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        items = [str(x).strip() for x in val if str(x or "").strip()]
        return "\n".join(items)
    return str(val).strip()


def _normalize_tags(val: Any) -> str:
    if val is None:
        return ""
    raw_items = val if isinstance(val, list) else parse_csv_tokens(val)
    seen = set()
    out: List[str] = []
    for x in raw_items:
        t = str(x or "").strip().lstrip("#＃").strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return ",".join(out)


_DATE_PARTS_RE = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[T\s].*)?$")


def _normalize_date_str(
    raw_val: Any,
    field_label: str,
    default_val: str,
    warnings: List[str],
) -> str:
    """日付文字列を YYYY-MM-DD へ正規化する（不正日付時は警告を付与して既定値へフォールバック: A-B3）."""
    s = str(raw_val or "").strip()
    if not s:
        return default_val
    m = _DATE_PARTS_RE.match(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return datetime(y, mo, d).strftime("%Y-%m-%d")
        except ValueError:
            pass
    warnings.append(
        f"{field_label} の値 `{s}` が有効な日付（YYYY-MM-DD）ではないため、"
        + (f"`{default_val}` へ正規化しました。" if default_val else "空欄へ正規化しました。")
    )
    return default_val


def _normalize_used_sources(raw_obj: Dict[str, Any], warnings: List[str]) -> str:
    val = raw_obj.get("used_sources")
    if val is None:
        val = raw_obj.get("used_sources_json")
    if val is None or val == "":
        return "{}"
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False)
    s = str(val).strip()
    try:
        parsed = json.loads(s)
        return json.dumps(parsed, ensure_ascii=False)
    except json.JSONDecodeError:
        warnings.append("used_sources が有効なJSONではないため、文字列リストとしてラップしました。")
        return json.dumps({"raw": s}, ensure_ascii=False)


def parse_asset_block(raw_text: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """貼り付けテキストから資産メタJSONを頑健に抽出・パース・正規化する.

    Returns:
        (normalized_dict, warnings) — 抽出・構文失敗時は (None, error_messages)
    """
    messages: List[str] = []
    if not str(raw_text or "").strip():
        return None, ["テキストが空です。AI出力末尾の `// === RESEARCH_PROMPT_HUB_ASSET_V1 ===` ブロックを貼り付けてください。"]

    cand_json, used_marker = _extract_candidate_json(raw_text)
    if not cand_json:
        if used_marker:
            return None, [
                f"マーカー `{ASSET_BLOCK_MARKER}` は検出されましたが、直後に有効なJSONブロックが見つかりませんでした。"
            ]
        return None, [
            f"マーカー `{ASSET_BLOCK_MARKER}` または ```json コードブロックが見つかりませんでした。"
            "AI出力の末尾ブロックをそのまま貼り付けてください。"
        ]

    if not used_marker:
        messages.append(
            f"マーカー `{ASSET_BLOCK_MARKER}` が省略されていたため、コードブロック／JSON本体から自動抽出しました。"
        )

    parsed, err_msg = _loads_json_relaxed(cand_json)
    if err_msg is not None or parsed is None:
        return None, [err_msg or "JSONのパースに失敗しました。"]

    if not isinstance(parsed, dict):
        return None, ["JSONのルート要素がオブジェクト（{...}）ではありません。"]

    persona = _normalize_enum(
        parsed.get("persona"), PERSONA_OPTIONS, _PERSONA_ALIASES, "HYBRID", "persona", messages
    )
    depth_level = _normalize_enum(
        parsed.get("depth_level"), DEPTH_OPTIONS, _DEPTH_ALIASES, "LV2", "depth_level", messages
    )
    target_tool = _normalize_enum(
        parsed.get("target_tool"), TARGET_ENV_OPTIONS, _TOOL_ALIASES, "DEEP_RESEARCH", "target_tool", messages
    )

    final_prompt_text = str(parsed.get("final_prompt_text", "") or "").strip()
    max_cell = LIMITS["HISTORY_CELL_MAX_CHARS"]
    if len(final_prompt_text) > max_cell:
        messages.append(
            f"final_prompt_text が {len(final_prompt_text):,} 文字あり、スプレッドシート1セル上限（{max_cell:,}字）を超過しています。"
            "保存時は48,000字で自動切り詰めされます（全文は .md ダウンロードで保管してください）。"
        )

    report_title = str(parsed.get("report_title", "") or "").strip()
    if not report_title:
        messages.append("report_title が空のため、フォーム上で件名を入力してください。")

    as_of_date = _normalize_date_str(
        parsed.get("as_of_date"), "as_of_date", today_jst_str(), messages
    )
    next_review_date = _normalize_date_str(
        parsed.get("next_review_date"), "next_review_date", "", messages
    )

    normalized: Dict[str, Any] = {
        "report_id": str(parsed.get("report_id", "") or "").strip(),
        "series_key": str(parsed.get("series_key", "") or "").strip(),
        "revision_no": safe_int(parsed.get("revision_no"), 0),
        "parent_report_id": str(parsed.get("parent_report_id", "") or "").strip(),
        "source_history_id": str(parsed.get("source_history_id", "") or "").strip(),
        "as_of_date": as_of_date,
        "report_title": report_title,
        "category_l1": str(parsed.get("category_l1", "") or "").strip(),
        "category_l2": str(parsed.get("category_l2", "") or "").strip(),
        "region_path": str(parsed.get("region_path", "") or "全国").strip() or "全国",
        "persona": persona,
        "depth_level": depth_level,
        "target_tool": target_tool,
        "key_issues": _normalize_key_issues(parsed.get("key_issues")),
        "executive_summary": str(parsed.get("executive_summary", "") or "").strip(),
        "used_sources_json": _normalize_used_sources(parsed, messages),
        "diff_from_prev": str(parsed.get("diff_from_prev", "") or "").strip(),
        "final_prompt_text": final_prompt_text,
        "report_doc_url": str(parsed.get("report_doc_url", "") or "").strip(),
        "next_review_date": next_review_date,
        "tags": _normalize_tags(parsed.get("tags")),
    }
    return normalized, messages
