"""ハブ・スプレッドシート（Research_Prompt_Hub_DB・全8シート）のキャッシュ読込＆非破壊書込クライアント."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import gspread
import pandas as pd
import streamlit as st
from google.oauth2.service_account import Credentials

from config import LIMITS, SHEET_COLUMNS, SHEET_NAMES, now_jst, to_bool

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]


def _get_hub_spreadsheet_id() -> str:
    google_sec = st.secrets.get("google", {})
    sp_id = str(google_sec.get("hub_spreadsheet_id", "")).strip()
    if not sp_id:
        raise ValueError("secrets.toml の [google].hub_spreadsheet_id が未設定です。")
    return sp_id


@st.cache_resource(show_spinner=False)
def _get_gspread_client() -> gspread.Client:
    sa_info = dict(st.secrets["gcp_service_account"])
    creds = Credentials.from_service_account_info(sa_info, scopes=SCOPES)
    return gspread.authorize(creds)


def _open_hub_spreadsheet() -> gspread.Spreadsheet:
    client = _get_gspread_client()
    return client.open_by_key(_get_hub_spreadsheet_id())


def rows_to_clean_dataframe(raw_values: List[List[Any]], expected_cols: List[str]) -> pd.DataFrame:
    """【S-1完全防御】1行目ヘッダー＋A列（主キー）非空の実データ行のみ DataFrame へ変換する.

    チェックボックス由来の `FALSE` のみが残った999行の空ゴミ行を完全に遮断し、
    旧v1.xシート（末尾拡張列が未追加の段階）でも不足列を空文字で安全補完する。
    """
    if not raw_values:
        return pd.DataFrame(columns=expected_cols)

    headers = [str(h or "").strip() for h in raw_values[0]]
    col_idx_map = {h: idx for idx, h in enumerate(headers) if h}
    if not col_idx_map:
        return pd.DataFrame(columns=expected_cols)

    records: List[Dict[str, Any]] = []
    for row_num, row in enumerate(raw_values[1:], start=2):
        # S-1: A列（主キー列）が空の行は Boolean 列に FALSE があっても完全スキップ
        pk_val = row[0] if len(row) > 0 else ""
        if pk_val is None or str(pk_val).strip() == "":
            continue

        rec: Dict[str, Any] = {"_row_number": row_num}
        for col in expected_cols:
            idx = col_idx_map.get(col)
            if idx is not None and idx < len(row):
                rec[col] = row[idx]
            else:
                rec[col] = ""
        records.append(rec)

    if not records:
        return pd.DataFrame(columns=expected_cols + ["_row_number"])
    return pd.DataFrame(records)


@st.cache_data(ttl=LIMITS["CACHE_TTL_SECONDS"], show_spinner=False)
def load_all_hub_sheets() -> Dict[str, pd.DataFrame]:
    """ハブ全8シートを5分キャッシュ付きで一括読込する."""
    ss = _open_hub_spreadsheet()
    loaded: Dict[str, pd.DataFrame] = {}
    for key, sheet_name in SHEET_NAMES.items():
        expected_cols = SHEET_COLUMNS[key]
        try:
            ws = ss.worksheet(sheet_name)
            values = ws.get_all_values()
            loaded[key] = rows_to_clean_dataframe(values, expected_cols)
        except gspread.WorksheetNotFound:
            loaded[key] = pd.DataFrame(columns=expected_cols + ["_row_number"])
    return loaded


def clear_hub_cache() -> None:
    """キャッシュを手動クリアして最新データを再読込可能にする."""
    load_all_hub_sheets.clear()


def truncate_for_sheet_cell(text: str, max_chars: int = LIMITS["HISTORY_CELL_MAX_CHARS"]) -> Tuple[str, bool]:
    """Googleスプレッドシート1セル上限（50,000字）に対し48,000字で安全に切り詰める（A-3）."""
    s = str(text or "")
    if len(s) <= max_chars:
        return s, False
    notice = "\n\n...（※セル文字数上限48,000字のため末尾を省略。全文はUIの.mdダウンロードから保存してください）"
    cut_len = max(0, max_chars - len(notice))
    return s[:cut_len] + notice, True


def update_topic_status(topic_id: str, new_status: str) -> Tuple[bool, str]:
    """01_Hot_Topics の指定 topic_id の status（P列）を非破壊更新する."""
    try:
        ss = _open_hub_spreadsheet()
        ws = ss.worksheet(SHEET_NAMES["topics"])
        values = ws.get_all_values()
        if not values:
            return False, "01_Hot_Topics が空です。"
        headers = [str(h).strip() for h in values[0]]
        if "topic_id" not in headers or "status" not in headers:
            return False, "topic_id または status 列が見つかりません。"
        id_col = headers.index("topic_id")
        st_col = headers.index("status") + 1
        for r_idx, row in enumerate(values[1:], start=2):
            if id_col < len(row) and str(row[id_col]).strip() == str(topic_id).strip():
                ws.update_cell(r_idx, st_col, new_status)
                clear_hub_cache()
                return True, f"{topic_id} のステータスを {new_status} へ更新しました。"
        return False, f"topic_id={topic_id} が見つかりませんでした。"
    except Exception as exc:
        return False, f"ステータス更新に失敗しました: {exc}"


def batch_mark_topics_used(topic_ids: List[str]) -> Tuple[int, str]:
    """バスケット選択された複数シグナルを一括で USED へ更新する（非破壊）."""
    target_set = {str(t).strip() for t in topic_ids if str(t).strip()}
    if not target_set:
        return 0, ""
    try:
        ss = _open_hub_spreadsheet()
        ws = ss.worksheet(SHEET_NAMES["topics"])
        values = ws.get_all_values()
        if not values:
            return 0, "01_Hot_Topics が空です。"
        headers = [str(h).strip() for h in values[0]]
        if "topic_id" not in headers or "status" not in headers:
            return 0, "必要列が見つかりません。"
        id_col = headers.index("topic_id")
        st_col = headers.index("status") + 1
        updated = 0
        for r_idx, row in enumerate(values[1:], start=2):
            if id_col < len(row) and str(row[id_col]).strip() in target_set:
                ws.update_cell(r_idx, st_col, "USED")
                updated += 1
        if updated > 0:
            clear_hub_cache()
        return updated, f"{updated}件のシグナルを USED に更新しました。"
    except Exception as exc:
        return 0, f"一括ステータス更新に失敗しました（指令書は画面上に保持されています）: {exc}"


def append_generation_history(record: Dict[str, Any]) -> Tuple[bool, str, bool]:
    """05_Generation_History の実質最終行（A列主キー基準）の次行へ安全に1行追記する（S-1 / A-3）."""
    try:
        ss = _open_hub_spreadsheet()
        ws = ss.worksheet(SHEET_NAMES["history"])
        values = ws.get_all_values()
        headers = [str(h).strip() for h in values[0]] if values else SHEET_COLUMNS["history"]

        # A列主キー基準の実質最終行を算出（チェックボックス空行対策）
        eff_last = 1
        for r_idx, row in enumerate(values[1:], start=2):
            if len(row) > 0 and str(row[0]).strip() != "":
                eff_last = r_idx

        prompt_safe, was_truncated = truncate_for_sheet_cell(str(record.get("generated_prompt", "")))
        payload = dict(record)
        payload["generated_prompt"] = prompt_safe
        if isinstance(payload.get("selected_sources_json"), (dict, list)):
            payload["selected_sources_json"] = json.dumps(
                payload["selected_sources_json"], ensure_ascii=False
            )

        out_row = [str(payload.get(col, "") if payload.get(col) is not None else "") for col in headers]
        next_row = eff_last + 1
        if ws.row_count < next_row:
            ws.add_rows(next_row - ws.row_count + 20)
        end_col_letter = gspread.utils.rowcol_to_a1(next_row, len(headers))
        ws.update(f"A{next_row}:{end_col_letter}", [out_row], value_input_option="RAW")
        clear_hub_cache()
        msg = f"履歴 {payload.get('history_id', '')} を保存しました。"
        if was_truncated:
            msg += "（長文のため48,000字で切り詰め保存。全文は .md ダウンロードをご利用ください）"
        return True, msg, was_truncated
    except Exception as exc:
        return False, f"履歴保存に失敗しました（生成済み指令書は画面上に保持されています）: {exc}", False


def update_history_review_and_watch(
    history_id: str,
    report_doc_url: str,
    next_review_date: str,
    memo: str,
    watch_series_ids: str,
    watch_keywords: str,
) -> Tuple[bool, str]:
    """05_Generation_History の成果物URL・次回見直し日・メモ・翌朝監視トリガーを更新する."""
    try:
        ss = _open_hub_spreadsheet()
        ws = ss.worksheet(SHEET_NAMES["history"])
        values = ws.get_all_values()
        if not values:
            return False, "05_Generation_History が空です。"
        headers = [str(h).strip() for h in values[0]]
        if "history_id" not in headers:
            return False, "history_id 列が見つかりません。"
        id_col = headers.index("history_id")

        target_row: Optional[int] = None
        for r_idx, row in enumerate(values[1:], start=2):
            if id_col < len(row) and str(row[id_col]).strip() == str(history_id).strip():
                target_row = r_idx
                break
        if target_row is None:
            return False, f"history_id={history_id} が見つかりませんでした。"

        updates = {
            "report_doc_url": str(report_doc_url or "").strip(),
            "next_review_date": str(next_review_date or "").strip(),
            "memo": str(memo or "").strip(),
            "watch_series_ids": str(watch_series_ids or "").strip(),
            "watch_keywords": str(watch_keywords or "").strip(),
        }
        cells_to_update = []
        for col_name, new_val in updates.items():
            if col_name in headers:
                c_idx = headers.index(col_name) + 1
                cells_to_update.append(gspread.Cell(row=target_row, col=c_idx, value=new_val))
        if cells_to_update:
            ws.update_cells(cells_to_update, value_input_option="RAW")
        clear_hub_cache()
        return True, f"履歴 {history_id} の成果物・監視トリガーを更新しました。"
    except Exception as exc:
        return False, f"履歴更新に失敗しました: {exc}"


def build_history_id() -> str:
    """一意の history_id（HIS_YYYYMMDD_HHMMSS_NNN）を生成する."""
    dt = now_jst()
    ms = int(dt.microsecond / 1000)
    return f"HIS_{dt.strftime('%Y%m%d_%H%M%S')}_{ms:03d}"


def get_hub_freshness_metrics(data: Dict[str, pd.DataFrame]) -> Dict[str, Any]:
    """サイドバー表示用の鮮度・有効DB数・アラート/Tier3件数メトリクスを算出する."""
    reg_df = data.get("registry", pd.DataFrame())
    snap_df = data.get("snapshot", pd.DataFrame())
    topics_df = data.get("topics", pd.DataFrame())

    active_dbs = 0
    last_sync_at = "未同期"
    if not reg_df.empty and "is_active" in reg_df.columns:
        active_mask = reg_df["is_active"].apply(to_bool)
        active_dbs = int(active_mask.sum())
        sync_vals = [str(v).strip() for v in reg_df["last_sync_at"].tolist() if str(v).strip()]
        if sync_vals:
            last_sync_at = max(sync_vals)

    tier3_count = 0
    if not snap_df.empty and "access_tier" in snap_df.columns:
        tier3_count = int((snap_df["access_tier"].astype(str) == "WEB_URL_FALLBACK").sum())

    new_alerts = 0
    gap_alerts = 0
    if not topics_df.empty and "status" in topics_df.columns:
        new_df = topics_df[topics_df["status"].astype(str).str.upper() == "NEW"]
        new_alerts = len(new_df)
        if "is_gap_alert" in new_df.columns:
            gap_alerts = int(new_df["is_gap_alert"].apply(to_bool).sum())

    return {
        "last_sync_at": last_sync_at,
        "active_db_count": active_dbs,
        "snapshot_count": len(snap_df),
        "tier3_count": tier3_count,
        "new_signal_count": new_alerts,
        "gap_alert_count": gap_alerts,
    }
