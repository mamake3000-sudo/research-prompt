"""ハブ・スプレッドシート（Research_Prompt_Hub_DB・全9シート）のキャッシュ読込＆非破壊書込クライアント."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import gspread
import pandas as pd
import streamlit as st
from google.oauth2.service_account import Credentials

from config import ASSET_STATUS_OPTIONS, LIMITS, SHEET_COLUMNS, SHEET_NAMES, now_jst, to_bool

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
        except Exception:
            if key == "assets":
                loaded[key] = pd.DataFrame(columns=expected_cols + ["_row_number"])
            else:
                raise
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
    """サイドバー表示用の鮮度・有効DB数・アラート/Tier3件数・異常検知メトリクスを算出する（S-6・A-6対応）."""
    reg_df = data.get("registry", pd.DataFrame())
    snap_df = data.get("snapshot", pd.DataFrame())
    topics_df = data.get("topics", pd.DataFrame())
    ext_df = data.get("external", pd.DataFrame())

    active_dbs = 0
    last_sync_at = "未同期"
    warn_dbs: List[Dict[str, str]] = []
    if reg_df is not None and not reg_df.empty and "is_active" in reg_df.columns:
        active_df = reg_df[reg_df["is_active"].apply(to_bool)]
        active_dbs = len(active_df)
        ok_sync_vals: List[str] = []
        all_sync_vals: List[str] = []
        for _, row in active_df.iterrows():
            st_val = str(row.get("last_sync_status", "") or "").strip().upper()
            sync_t = str(row.get("last_sync_at", "") or "").strip()
            if sync_t:
                all_sync_vals.append(sync_t)
                if st_val == "OK":
                    ok_sync_vals.append(sync_t)
            if st_val and st_val != "OK":
                warn_dbs.append({
                    "db_id": str(row.get("db_id", "")).strip(),
                    "db_name": str(row.get("db_name", "")).strip(),
                    "status": st_val,
                    "last_sync_at": sync_t,
                    "message": str(row.get("last_sync_message", "") or "").strip(),
                })
        if ok_sync_vals:
            last_sync_at = max(ok_sync_vals)
        elif all_sync_vals:
            last_sync_at = max(all_sync_vals)

    error_external_sources: List[Dict[str, str]] = []
    external_rss_count = 0
    external_yt_count = 0
    if ext_df is not None and not ext_df.empty and "is_active" in ext_df.columns:
        active_ext = ext_df[ext_df["is_active"].apply(to_bool)]
        for _, row in active_ext.iterrows():
            stype = str(row.get("source_type", "") or "").strip().upper()
            if stype in ("RSS_FEED", "ATOM_FEED"):
                external_rss_count += 1
            elif stype == "YT_LOG_SHEET":
                external_yt_count += 1
            fst = str(row.get("last_fetch_status", "") or "").strip().upper()
            if fst and fst != "OK":
                error_external_sources.append({
                    "ext_id": str(row.get("ext_id", "")).strip(),
                    "source_name": str(row.get("source_name", "")).strip(),
                    "status": fst,
                    "error_msg": str(row.get("last_error_msg", "") or "").strip(),
                })

    tier3_count = 0
    if snap_df is not None and not snap_df.empty and "access_tier" in snap_df.columns:
        tier3_count = int((snap_df["access_tier"].astype(str) == "WEB_URL_FALLBACK").sum())

    new_alerts = 0
    gap_alerts = 0
    if topics_df is not None and not topics_df.empty and "status" in topics_df.columns:
        new_df = topics_df[topics_df["status"].astype(str).str.upper() == "NEW"]
        new_alerts = len(new_df)
        if "is_gap_alert" in new_df.columns:
            gap_alerts = int(new_df["is_gap_alert"].apply(to_bool).sum())

    assets_df = data.get("assets", pd.DataFrame())
    active_asset_count = 0
    due_asset_count = 0
    if assets_df is not None and not assets_df.empty and "status" in assets_df.columns:
        active_assets = assets_df[
            assets_df["status"].astype(str).str.strip().str.upper() == "ACTIVE"
        ]
        active_asset_count = len(active_assets)
        if active_asset_count > 0 and "next_review_date" in active_assets.columns:
            today_str = now_jst().strftime("%Y-%m-%d")
            for raw_rev in active_assets["next_review_date"]:
                if pd.isna(raw_rev):
                    continue
                rev_s = str(raw_rev).strip()[:10].replace("/", "-")
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", rev_s) and rev_s <= today_str:
                    due_asset_count += 1

    return {
        "last_sync_at": last_sync_at,
        "active_db_count": active_dbs,
        "snapshot_count": len(snap_df) if snap_df is not None else 0,
        "tier3_count": tier3_count,
        "new_signal_count": new_alerts,
        "gap_alert_count": gap_alerts,
        "warn_dbs": warn_dbs,
        "error_external_sources": error_external_sources,
        "external_rss_count": external_rss_count,
        "external_yt_count": external_yt_count,
        "active_asset_count": active_asset_count,
        "due_asset_count": due_asset_count,
    }


# ==============================================================================
# v2.2.0: 08_Report_Asset_Ledger（レポート＆最終プロンプト資産庫）操作関数群
# ==============================================================================

_SERIES_PREFIX_BRACKET_RE = re.compile(r"^(?:【[^】]*】|\[[^\]]*\]|\s)+")
_SERIES_REV_SUFFIX_RE = re.compile(r"(?:[\s_\-（）()]*?(?:rev\.?\s*\d+|第\d+版|v\d+(?:\.\d+)*))$", re.IGNORECASE)
_SERIES_NON_WORD_RE = re.compile(r"[\s\u3000/／・,、。:：;；\-—_()（）\[\]【】「」『』]+")


def build_report_id() -> str:
    """一意の report_id（RPT_YYYYMMDD_HHMMSS_NNN）を生成する."""
    dt = now_jst()
    ms = int(dt.microsecond / 1000)
    return f"RPT_{dt.strftime('%Y%m%d_%H%M%S')}_{ms:03d}"


def build_series_key(category_l2: str, title: str) -> str:
    """中分類とレポート件名から決定論的な series_key（改版系列識別子）を生成する."""
    cat_norm = unicodedata.normalize("NFKC", str(category_l2 or "").strip())
    title_norm = unicodedata.normalize("NFKC", str(title or "").strip())
    title_norm = _SERIES_PREFIX_BRACKET_RE.sub("", title_norm).strip()
    title_norm = _SERIES_REV_SUFFIX_RE.sub("", title_norm).strip()

    cat_clean = _SERIES_NON_WORD_RE.sub("", cat_norm).lower()
    title_clean = _SERIES_NON_WORD_RE.sub("", title_norm).lower()
    seed = f"{cat_clean}|{title_clean}"
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:10].upper()

    cat_prefix = re.sub(r"[^0-9A-Za-zぁ-んァ-ヶ一-龥]+", "", cat_norm)[:12] or "GEN"
    return f"SER_{cat_prefix}_{digest}"


def append_report_asset(
    record: Dict[str, Any],
    supersede_parent: bool = True,
) -> Tuple[bool, str, bool]:
    """08_Report_Asset_Ledger の実質最終行の次行へ安全に1行追記する（48,000字ガード＆旧版自動SUPERSEDED）."""
    try:
        ss = _open_hub_spreadsheet()
        try:
            ws = ss.worksheet(SHEET_NAMES["assets"])
        except gspread.WorksheetNotFound:
            return (
                False,
                "08_Report_Asset_Ledger シートが未作成です。先にスプレッドシート側で資産庫シートをセットアップしてください。",
                False,
            )

        values = ws.get_all_values()
        headers = [str(h).strip() for h in values[0]] if values else SHEET_COLUMNS["assets"]

        # A列（report_id）基準の実質最終行を算出
        eff_last = 1
        for r_idx, row in enumerate(values[1:], start=2):
            if len(row) > 0 and str(row[0]).strip() != "":
                eff_last = r_idx

        payload = dict(record)
        if not str(payload.get("report_id", "") or "").strip():
            payload["report_id"] = build_report_id()
        if not str(payload.get("series_key", "") or "").strip():
            payload["series_key"] = build_series_key(
                str(payload.get("category_l2", "")),
                str(payload.get("report_title", "")),
            )
        if not str(payload.get("created_at", "") or "").strip():
            payload["created_at"] = now_jst().strftime("%Y-%m-%d %H:%M:%S")
        if not str(payload.get("status", "") or "").strip():
            payload["status"] = "ACTIVE"

        prompt_safe, was_truncated = truncate_for_sheet_cell(
            str(payload.get("final_prompt_text", "") or ""),
            LIMITS["HISTORY_CELL_MAX_CHARS"],
        )
        payload["final_prompt_text"] = prompt_safe

        if isinstance(payload.get("used_sources_json"), (dict, list)):
            payload["used_sources_json"] = json.dumps(
                payload["used_sources_json"], ensure_ascii=False
            )

        # A-B1: ①新行追記（ws.update）を先に実行 → ②成功後に旧ACTIVE行を SUPERSEDED へ更新
        out_row = [str(payload.get(col, "") if payload.get(col) is not None else "") for col in headers]
        next_row = eff_last + 1
        if ws.row_count < next_row:
            ws.add_rows(next_row - ws.row_count + 20)
        end_col_letter = gspread.utils.rowcol_to_a1(next_row, len(headers))
        ws.update(f"A{next_row}:{end_col_letter}", [out_row], value_input_option="RAW")

        superseded_count = 0
        supersede_warn = ""
        try:
            if supersede_parent and len(values) > 1 and "status" in headers:
                id_col = headers.index("report_id") if "report_id" in headers else 0
                ser_col = headers.index("series_key") if "series_key" in headers else -1
                st_col_0 = headers.index("status")
                new_rid = str(payload.get("report_id", "")).strip()
                parent_rid = str(payload.get("parent_report_id", "") or "").strip()
                target_ser = str(payload.get("series_key", "") or "").strip()

                cells_to_supersede = []
                for r_idx, row in enumerate(values[1:], start=2):
                    cur_rid = str(row[id_col]).strip() if id_col < len(row) else ""
                    if not cur_rid or cur_rid == new_rid:
                        continue
                    cur_st = str(row[st_col_0]).strip().upper() if st_col_0 < len(row) else ""
                    if cur_st != "ACTIVE":
                        continue
                    cur_ser = str(row[ser_col]).strip() if (ser_col >= 0 and ser_col < len(row)) else ""
                    match_parent = bool(parent_rid and cur_rid == parent_rid)
                    match_series = bool(target_ser and cur_ser == target_ser)
                    if match_parent or match_series:
                        cells_to_supersede.append(
                            gspread.Cell(row=r_idx, col=st_col_0 + 1, value="SUPERSEDED")
                        )
                if cells_to_supersede:
                    ws.update_cells(cells_to_supersede, value_input_option="RAW")
                    superseded_count = len(cells_to_supersede)
        except Exception as sup_exc:
            supersede_warn = (
                f"（※警告: 新規資産は保存済ですが旧ACTIVE版のSUPERSEDED更新に失敗しました: {sup_exc}）"
            )
        finally:
            clear_hub_cache()

        msg = f"資産 {payload['report_id']}（Rev.{payload.get('revision_no', 1)}）を 08_Report_Asset_Ledger へ保存しました。"
        if superseded_count > 0:
            msg += f"（旧ACTIVE版 {superseded_count}件を SUPERSEDED へ自動更新）"
        if supersede_warn:
            msg += supersede_warn
        if was_truncated:
            msg += "（※最終プロンプトが48,000字超過のため末尾を切り詰め保存）"
        return True, msg, was_truncated
    except Exception as exc:
        return False, f"資産台帳への保存に失敗しました: {exc}", False


def update_report_asset_status(report_id: str, new_status: str) -> Tuple[bool, str]:
    """08_Report_Asset_Ledger の指定 report_id の status 列を非破壊更新する."""
    rid_clean = str(report_id or "").strip()
    if not rid_clean:
        return False, "report_id が空のためステータス更新を中止しました。"
    st_upper = str(new_status or "").strip().upper()
    if st_upper not in ASSET_STATUS_OPTIONS:
        return False, f"無効なステータスです: {new_status}（許容値: {', '.join(ASSET_STATUS_OPTIONS)}）"
    try:
        ss = _open_hub_spreadsheet()
        ws = ss.worksheet(SHEET_NAMES["assets"])
        values = ws.get_all_values()
        if not values:
            return False, "08_Report_Asset_Ledger が空です。"
        headers = [str(h).strip() for h in values[0]]
        if "report_id" not in headers or "status" not in headers:
            return False, "report_id または status 列が見つかりません。"
        id_col = headers.index("report_id")
        st_col = headers.index("status") + 1
        for r_idx, row in enumerate(values[1:], start=2):
            if id_col < len(row) and str(row[id_col]).strip() == rid_clean:
                ws.update_cell(r_idx, st_col, st_upper)
                clear_hub_cache()
                return True, f"{rid_clean} のステータスを {st_upper} へ更新しました。"
        return False, f"report_id={report_id} が見つかりませんでした。"
    except Exception as exc:
        return False, f"資産ステータス更新に失敗しました: {exc}"


def update_report_asset_meta(
    report_id: str,
    report_doc_url: str,
    next_review_date: str,
    tags: str,
) -> Tuple[bool, str]:
    """08_Report_Asset_Ledger の report_doc_url / next_review_date / tags を非破壊更新する."""
    rid_clean = str(report_id or "").strip()
    if not rid_clean:
        return False, "report_id が空のためメタ情報更新を中止しました。"
    try:
        ss = _open_hub_spreadsheet()
        ws = ss.worksheet(SHEET_NAMES["assets"])
        values = ws.get_all_values()
        if not values:
            return False, "08_Report_Asset_Ledger が空です。"
        headers = [str(h).strip() for h in values[0]]
        if "report_id" not in headers:
            return False, "report_id 列が見つかりません。"
        id_col = headers.index("report_id")

        target_row: Optional[int] = None
        for r_idx, row in enumerate(values[1:], start=2):
            if id_col < len(row) and str(row[id_col]).strip() == rid_clean:
                target_row = r_idx
                break
        if target_row is None:
            return False, f"report_id={report_id} が見つかりませんでした。"

        updates = {
            "report_doc_url": str(report_doc_url or "").strip(),
            "next_review_date": str(next_review_date or "").strip(),
            "tags": str(tags or "").strip(),
        }
        cells_to_update = []
        for col_name, new_val in updates.items():
            if col_name in headers:
                c_idx = headers.index(col_name) + 1
                cells_to_update.append(gspread.Cell(row=target_row, col=c_idx, value=new_val))
        if cells_to_update:
            ws.update_cells(cells_to_update, value_input_option="RAW")
        clear_hub_cache()
        return True, f"資産 {report_id} のURL・次回見直し日・タグを更新しました。"
    except Exception as exc:
        return False, f"資産メタ情報更新に失敗しました: {exc}"
