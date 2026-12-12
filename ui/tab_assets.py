"""タブ4：レポート＆最終プロンプト資産庫（検索・改版履歴／最新データでリバイス＆差分比較／1ペースト登録＆Google Docs自動保存）."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st

from config import (
    ACCESS_TIER_META,
    ALL_REAL_NOTEBOOKS,
    ASSET_STATUS_OPTIONS,
    CONFIDENTIALITY_NOTICE,
    DEFAULT_REPORT_ARCHIVE_FOLDER_ID,
    DEPTH_OPTIONS,
    LIMITS,
    PERSONA_OPTIONS,
    TARGET_ENV_OPTIONS,
    normalize_notebook_name,
    now_jst,
    parse_csv_tokens,
    safe_int,
    to_bool,
    today_jst_str,
)
from services.asset_parser import (
    ASSET_BLOCK_MARKER,
    extract_markdown_body_before_marker,
    parse_asset_block,
)
from services.doc_publisher import (
    build_standard_doc_title,
    is_doc_publisher_configured,
    publish_report_to_google_doc,
)
from services.meta_prompt_engine import (
    build_asset_revise_prompt,
    extract_new_sources_since,
)
from services.sheets_client import (
    append_generation_history,
    append_report_asset,
    build_history_id,
    build_report_id,
    build_series_key,
    update_report_asset_meta,
    update_report_asset_status,
)
from ui.widgets import single_pill_selector

SUBVIEWS = [
    "🔎 ① 検索・閲覧＆改版履歴",
    "🔄 ② 最新データでリバイス＆差分比較",
    "📥 ③ 1ペースト登録＆Google Docs自動保存",
]

_STATUS_BADGES: Dict[str, str] = {
    "ACTIVE": "🟢 ACTIVE",
    "SUPERSEDED": "🟡 SUPERSEDED（旧版）",
    "ARCHIVED": "⚪ ARCHIVED",
}


def _safe_parse_json(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    s = str(raw or "").strip()
    if not s:
        return {}
    try:
        return json.loads(s)
    except Exception:
        return {}


def _extract_notebooks_from_asset(asset_row: Dict[str, Any], categories_df: pd.DataFrame) -> List[str]:
    """資産の used_sources_json およびカテゴリーマスタから初期選択Notebook一覧を復元する."""
    out: List[str] = []
    parsed = _safe_parse_json(asset_row.get("used_sources_json"))
    if isinstance(parsed, dict):
        for k in ("notebooks", "priority_notebooks"):
            vals = parsed.get(k) or []
            if isinstance(vals, list):
                for nb in vals:
                    norm = normalize_notebook_name(str(nb))
                    if norm and norm in ALL_REAL_NOTEBOOKS and norm not in out:
                        out.append(norm)
    if not out and categories_df is not None and not categories_df.empty:
        c2 = str(asset_row.get("category_l2", "") or "").strip()
        if c2:
            sub = categories_df[categories_df["category_l2"].astype(str).str.strip() == c2]
            if not sub.empty:
                for nb in parse_csv_tokens(sub.iloc[0].get("priority_notebooks")):
                    norm = normalize_notebook_name(nb)
                    if norm and norm in ALL_REAL_NOTEBOOKS and norm not in out:
                        out.append(norm)
    return out


def _lookup_cat_id(categories_df: pd.DataFrame, category_l2: str) -> str:
    if categories_df is not None and not categories_df.empty and category_l2:
        sub = categories_df[categories_df["category_l2"].astype(str).str.strip() == str(category_l2).strip()]
        if not sub.empty:
            cid = str(sub.iloc[0].get("cat_id", "") or "").strip()
            if cid:
                return cid
    return "GEN"


def _suggest_revision_for_series(
    assets_df: pd.DataFrame,
    series_key: str,
) -> Tuple[int, str, Optional[Dict[str, Any]]]:
    """既存 assets_df 内に同一 series_key がある場合、(次Rev番号, 親report_id, 最新行) を返す."""
    if assets_df is None or assets_df.empty or not series_key:
        return 1, "", None
    sub = assets_df[assets_df["series_key"].astype(str).str.strip() == str(series_key).strip()]
    if sub.empty:
        return 1, "", None
    rows = sub.to_dict(orient="records")
    max_rev = max(safe_int(r.get("revision_no"), 1) for r in rows)
    active_rows = [r for r in rows if str(r.get("status", "")).strip().upper() == "ACTIVE"]
    if active_rows:
        active_rows.sort(key=lambda x: (safe_int(x.get("revision_no"), 1), str(x.get("as_of_date", ""))), reverse=True)
        latest = active_rows[0]
    else:
        rows.sort(key=lambda x: (safe_int(x.get("revision_no"), 1), str(x.get("as_of_date", ""))), reverse=True)
        latest = rows[0]
    return max_rev + 1, str(latest.get("report_id", "") or "").strip(), latest


def _render_subview_browse(
    assets_df: pd.DataFrame,
    categories_df: pd.DataFrame,
) -> None:
    """① 検索・閲覧＆改版履歴."""
    st.markdown("### 🔎 レポート＆最終プロンプト資産の検索・閲覧・改版履歴")

    if assets_df is None or assets_df.empty:
        st.info(
            "まだ `08_Report_Asset_Ledger` にレポート資産が登録されていません。"
            "「📥 ③ 1ペースト登録＆Google Docs自動保存」から初回登録を行ってください。"
        )
        if st.button("📥 ③ 1ペースト登録へ進む", type="primary", key="btn_empty_browse_to_reg"):
            st.session_state["_pending_asset_subview"] = SUBVIEWS[2]
            st.rerun()
        return

    # A-U4: フィルタ一括リセットの描画前反映
    if st.session_state.pop("_pending_asset_filter_reset", False):
        for fk in (
            "asset_flt_l1",
            "asset_flt_l2",
            "asset_flt_region",
            "asset_flt_persona",
            "asset_flt_depth",
            "asset_flt_statuses",
            "asset_flt_kw",
        ):
            st.session_state.pop(fk, None)

    df = assets_df.copy()
    df["_rev_int"] = df["revision_no"].apply(lambda v: safe_int(v, 1))
    df = df.sort_values(by=["as_of_date", "created_at", "_rev_int"], ascending=[False, False, False])

    # KPIメトリクス
    total_cnt = len(df)
    active_cnt = int((df["status"].astype(str).str.upper() == "ACTIVE").sum())
    series_cnt = int(df["series_key"].astype(str).str.strip().replace("", pd.NA).dropna().nunique())
    doc_linked_cnt = int((df["report_doc_url"].astype(str).str.strip() != "").sum())
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("総資産レコード数", f"{total_cnt}件")
    m2.metric("🟢 現行最新版（ACTIVE）", f"{active_cnt}件")
    m3.metric("📚 独立テーマ系列数", f"{series_cnt}系列")
    m4.metric("📄 Google Doc連携済", f"{doc_linked_cnt}件")

    # 2階層カテゴリーピル（ui/widgets.py 共通ピル・v2.2.2: マスタ＋実データ完全連動＆件数バッジ表示）
    l1_series_clean = df["category_l1"].fillna("").astype(str).str.strip()
    l1_counts: Dict[str, int] = l1_series_clean[l1_series_clean != ""].value_counts().to_dict()

    l1_from_master: List[str] = []
    if categories_df is not None and not categories_df.empty and "category_l1" in categories_df.columns:
        l1_from_master = [str(x).strip() for x in categories_df["category_l1"].dropna().unique().tolist() if str(x).strip()]
    l1_from_data = [str(x).strip() for x in df["category_l1"].dropna().unique().tolist() if str(x).strip()]
    l1_opts = ["すべて"] + list(dict.fromkeys(l1_from_master + l1_from_data))
    sel_l1 = single_pill_selector(
        "大分類フィルター",
        options=l1_opts,
        key="asset_flt_l1",
        format_func=lambda x: f"すべて ({total_cnt})" if x == "すべて" else f"{x} ({l1_counts.get(x, 0)})",
    )

    l2_from_master: List[str] = []
    if (
        categories_df is not None
        and not categories_df.empty
        and "category_l2" in categories_df.columns
    ):
        if sel_l1 == "すべて":
            l2_from_master = [str(x).strip() for x in categories_df["category_l2"].dropna().unique().tolist() if str(x).strip()]
        elif "category_l1" in categories_df.columns:
            cat_l1_clean = categories_df["category_l1"].fillna("").astype(str).str.strip()
            l2_from_master = [
                str(x).strip()
                for x in categories_df[cat_l1_clean == sel_l1]["category_l2"].dropna().unique().tolist()
                if str(x).strip()
            ]

    if sel_l1 == "すべて":
        df_l1_scope = df
    else:
        df_l1_scope = df[l1_series_clean == sel_l1]

    l2_all_cnt = len(df_l1_scope)
    l2_series_clean = df_l1_scope["category_l2"].fillna("").astype(str).str.strip()
    l2_counts: Dict[str, int] = l2_series_clean[l2_series_clean != ""].value_counts().to_dict()
    l2_from_data = [str(x).strip() for x in df_l1_scope["category_l2"].dropna().unique().tolist() if str(x).strip()]

    l2_opts = ["すべて"] + list(dict.fromkeys(l2_from_master + l2_from_data))
    sel_l2 = single_pill_selector(
        "中分類フィルター",
        options=l2_opts,
        key="asset_flt_l2",
        format_func=lambda x: f"すべて ({l2_all_cnt})" if x == "すべて" else f"{x} ({l2_counts.get(x, 0)})",
    )

    # 地域・視点・深度・ステータス・キーワード
    fc1, fc2, fc3, fc4, fc5 = st.columns([1.2, 1.1, 1.0, 1.3, 1.6])
    region_opts = ["すべて"] + sorted({str(x).strip() for x in df["region_path"].dropna().tolist() if str(x).strip()})
    sel_region = fc1.selectbox("地域", options=region_opts, key="asset_flt_region")
    sel_persona = fc2.selectbox(
        "視点",
        options=["すべて"] + list(PERSONA_OPTIONS.keys()),
        format_func=lambda x: "すべて" if x == "すべて" else PERSONA_OPTIONS.get(x, x),
        key="asset_flt_persona",
    )
    sel_depth = fc3.selectbox("深度", options=["すべて"] + list(DEPTH_OPTIONS.keys()), key="asset_flt_depth")
    sel_statuses = fc4.multiselect(
        "ステータス（既定ACTIVE）",
        options=ASSET_STATUS_OPTIONS,
        default=["ACTIVE"],
        key="asset_flt_statuses",
    )
    kw = fc5.text_input("横断キーワード検索", placeholder="件名・論点・要約・タグ・ID", key="asset_flt_kw")

    # フィルタ適用
    filtered_rows: List[Dict[str, Any]] = []
    kw_low = kw.strip().lower()
    for _, row in df.iterrows():
        r = row.to_dict()
        if sel_l1 != "すべて" and str(r.get("category_l1", "")).strip() != sel_l1:
            continue
        if sel_l2 != "すべて" and str(r.get("category_l2", "")).strip() != sel_l2:
            continue
        if sel_region != "すべて" and str(r.get("region_path", "")).strip() != sel_region:
            continue
        if sel_persona != "すべて" and str(r.get("persona", "")).strip().upper() != sel_persona:
            continue
        if sel_depth != "すべて" and str(r.get("depth_level", "")).strip().upper() != sel_depth:
            continue
        st_u = str(r.get("status", "ACTIVE") or "ACTIVE").strip().upper()
        if sel_statuses and st_u not in sel_statuses:
            continue
        if kw_low:
            hay = " ".join(
                str(r.get(k, "") or "")
                for k in (
                    "report_id", "series_key", "report_title", "category_l1", "category_l2",
                    "region_path", "key_issues", "executive_summary", "diff_from_prev", "tags",
                )
            ).lower()
            if kw_low not in hay:
                continue
        filtered_rows.append(r)

    cnt_col, rst_col = st.columns([3.2, 1.0])
    cnt_col.caption(f"該当件数: **{len(filtered_rows)}件**（全{total_cnt}件中）")
    if rst_col.button("🔄 フィルタ一括リセット", use_container_width=True, key="btn_reset_asset_filters"):
        st.session_state["_pending_asset_filter_reset"] = True
        st.rerun()
    if not filtered_rows:
        st.warning("現在の絞り込み条件に一致する資産はありません。ステータスやカテゴリー条件を緩めてお試しください。")
        return

    # 一覧テーブル
    table_rows = []
    for r in filtered_rows:
        st_u = str(r.get("status", "ACTIVE") or "ACTIVE").strip().upper()
        table_rows.append({
            "状態": _STATUS_BADGES.get(st_u, st_u),
            "基準日": str(r.get("as_of_date", ""))[:10],
            "Rev": f"Rev.{safe_int(r.get('revision_no'), 1)}",
            "レポート件名": str(r.get("report_title", "(無題)")),
            "中分類": str(r.get("category_l2", "")),
            "地域": str(r.get("region_path", "全国") or "全国"),
            "視点": str(r.get("persona", "")),
            "深度": str(r.get("depth_level", "")),
            "Doc": "📄" if str(r.get("report_doc_url", "")).strip() else "-",
            "タグ": str(r.get("tags", "")),
            "ID": str(r.get("report_id", "")),
        })
    st.dataframe(pd.DataFrame(table_rows), hide_index=True, use_container_width=True)

    # 詳細表示する資産の選択
    id_to_row = {str(r["report_id"]): r for r in filtered_rows}
    sel_rid = st.selectbox(
        "詳細を閲覧する資産を選択",
        options=list(id_to_row.keys()),
        format_func=lambda rid: (
            f"{str(id_to_row[rid].get('as_of_date', ''))[:10]} ｜ "
            f"Rev.{safe_int(id_to_row[rid].get('revision_no'), 1)} ｜ "
            f"{id_to_row[rid].get('report_title', '(無題)')} [{id_to_row[rid].get('status', 'ACTIVE')}]"
        ),
        key="asset_selected_detail_id",
    )
    asset = id_to_row[sel_rid]
    st.divider()

    # 選択資産の詳細カード
    rev_no = safe_int(asset.get("revision_no"), 1)
    st_u = str(asset.get("status", "ACTIVE") or "ACTIVE").strip().upper()
    h1, h2 = st.columns([3, 1.3])
    with h1:
        st.markdown(f"#### 📄 {asset.get('report_title', '(無題)')}  `Rev.{rev_no}`  ({_STATUS_BADGES.get(st_u, st_u)})")
        st.caption(
            f"ID: `{sel_rid}` ｜ 系列: `{asset.get('series_key', '')}` ｜ "
            f"基準日: `{str(asset.get('as_of_date', ''))[:10]}` ｜ "
            f"分類: `{asset.get('category_l1', '')} ＞ {asset.get('category_l2', '')}` ｜ "
            f"地域: `{asset.get('region_path', '全国')}`"
        )
    with h2:
        if st.button("🔄 この資産を最新データでリバイス", type="primary", use_container_width=True, key=f"go_rev_{sel_rid}"):
            st.session_state["_pending_revise_target_id"] = sel_rid
            st.session_state["_pending_asset_subview"] = SUBVIEWS[1]
            st.rerun()

    doc_url = str(asset.get("report_doc_url", "") or "").strip()
    if doc_url:
        st.markdown(f"- **Google Doc / レポートURL**: [{doc_url}]({doc_url})")
    else:
        st.caption("- Google Doc URL: 未登録（下のメタ情報編集フォームから追記可能）")

    c_left, c_right = st.columns(2)
    with c_left:
        st.markdown("**🎯 結論サマリー（Executive Summary）**")
        st.info(str(asset.get("executive_summary", "") or "（未登録）"))
        st.markdown("**📌 主要論点（Key Issues）**")
        st.markdown(str(asset.get("key_issues", "") or "（未登録）").replace("\n", "  \n"))
    with c_right:
        st.markdown("**🔀 前回版からの差分要約（Diff from Prev）**")
        st.write(str(asset.get("diff_from_prev", "") or "（初回版または記載なし）"))
        st.markdown("**📚 使用ソース・統計・Notebook（used_sources_json）**")
        parsed_src = _safe_parse_json(asset.get("used_sources_json"))
        if parsed_src:
            st.json(parsed_src)
        else:
            st.caption("（未登録）")

    # 最終プロンプト全文＆ダウンロード
    final_prompt = str(asset.get("final_prompt_text", "") or "")
    with st.expander(f"📝 最終確定プロンプト全文（{len(final_prompt):,}文字）", expanded=False):
        if final_prompt:
            with st.container(height=420):
                st.code(final_prompt, language="markdown", wrap_lines=True)
            st.download_button(
                "📥 最終プロンプトを .md ダウンロード",
                data=final_prompt.encode("utf-8"),
                file_name=f"{sel_rid}_Rev{rev_no}_prompt.md",
                mime="text/markdown",
                key=f"dl_asset_prompt_{sel_rid}",
            )
        else:
            st.caption("最終プロンプトが未登録です。")

    # 同一 series_key の改版履歴タイムライン
    skey = str(asset.get("series_key", "") or "").strip()
    if skey:
        same_series = df[df["series_key"].astype(str).str.strip() == skey].sort_values(
            by=["_rev_int", "as_of_date"], ascending=[False, False]
        )
        with st.expander(f"🕒 同一シリーズ改版履歴タイムライン（{skey} / 全{len(same_series)}版）", expanded=len(same_series) > 1):
            tl_rows = []
            for _, sr in same_series.iterrows():
                tl_rows.append({
                    "Rev": f"Rev.{safe_int(sr.get('revision_no'), 1)}",
                    "状態": _STATUS_BADGES.get(str(sr.get("status", "")).upper(), str(sr.get("status", ""))),
                    "基準日": str(sr.get("as_of_date", ""))[:10],
                    "レポートID": str(sr.get("report_id", "")),
                    "前回差分要約": str(sr.get("diff_from_prev", "") or "-")[:100],
                    "Google Doc URL": str(sr.get("report_doc_url", "") or "-"),
                })
            st.dataframe(pd.DataFrame(tl_rows), hide_index=True, use_container_width=True)

    # ステータス変更 ＆ URL/次回見直し日/タグ追記フォーム
    with st.expander("⚙️ ステータス変更 ＆ URL・次回見直し日・タグの追記", expanded=False):
        sc1, sc2 = st.columns([1.2, 2.2])
        with sc1:
            new_st = st.selectbox(
                "ステータス変更",
                options=ASSET_STATUS_OPTIONS,
                index=ASSET_STATUS_OPTIONS.index(st_u) if st_u in ASSET_STATUS_OPTIONS else 0,
                key=f"chg_st_sel_{sel_rid}",
            )
            if st.button("ステータスを更新", key=f"chg_st_btn_{sel_rid}", use_container_width=True):
                ok, msg = update_report_asset_status(sel_rid, new_st)
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()
        with sc2:
            with st.form(key=f"edit_asset_meta_{sel_rid}"):
                m_url = st.text_input("Google Doc / レポートURL", value=doc_url)
                mc1, mc2 = st.columns(2)
                m_rev_d = mc1.text_input("次回見直し予定日（YYYY-MM-DD）", value=str(asset.get("next_review_date", "") or "")[:10])
                m_tags = mc2.text_input("タグ（カンマ区切り）", value=str(asset.get("tags", "") or ""))
                if st.form_submit_button("💾 メタ情報を更新"):
                    ok, msg = update_report_asset_meta(sel_rid, m_url, m_rev_d, m_tags)
                    (st.success if ok else st.error)(msg)
                    if ok:
                        st.rerun()


def _render_subview_revise(
    hub_data: Dict[str, pd.DataFrame],
    cfg: Dict[str, Any],
) -> None:
    """② 最新データでリバイス＆差分比較."""
    st.markdown("### 🔄 既存レポート資産を最新データでリバイス＆4列差分比較")
    assets_df = hub_data.get("assets", pd.DataFrame())
    categories_df = hub_data.get("categories", pd.DataFrame())

    if assets_df is None or assets_df.empty:
        st.info("リバイス対象となる資産がまだ登録されていません。先に「📥 ③ 1ペースト登録」から資産を登録してください。")
        if st.button("📥 ③ 1ペースト登録へ進む", type="primary", key="btn_empty_revise_to_reg"):
            st.session_state["_pending_asset_subview"] = SUBVIEWS[2]
            st.rerun()
        return

    df = assets_df.copy()
    df["_rev_int"] = df["revision_no"].apply(lambda v: safe_int(v, 1))
    df["_is_active"] = df["status"].astype(str).str.upper() == "ACTIVE"
    df = df.sort_values(by=["_is_active", "as_of_date", "_rev_int"], ascending=[False, False, False])
    records = df.to_dict(orient="records")
    id_map = {str(r["report_id"]): r for r in records}
    id_list = list(id_map.keys())

    # A-U4: ①→②ジャンプを描画前 _pending_revise_target_id 経由で asset_revise_selector へ直接セット
    pending_target = st.session_state.pop("_pending_revise_target_id", None)
    if pending_target in id_map:
        st.session_state["asset_revise_selector"] = pending_target
    elif st.session_state.get("asset_revise_selector") not in id_map:
        st.session_state["asset_revise_selector"] = id_list[0]

    sel_rid = st.selectbox(
        "リバイス元のレポート資産を選択（ACTIVE優先表示）",
        options=id_list,
        format_func=lambda rid: (
            f"[{id_map[rid].get('status', 'ACTIVE')}] {str(id_map[rid].get('as_of_date', ''))[:10]} ｜ "
            f"Rev.{safe_int(id_map[rid].get('revision_no'), 1)} ｜ {id_map[rid].get('report_title', '(無題)')}"
        ),
        key="asset_revise_selector",
    )
    asset = id_map[sel_rid]

    prev_as_of = str(asset.get("as_of_date", "") or "")[:10]
    cat_l1 = str(asset.get("category_l1", "") or "")
    cat_l2 = str(asset.get("category_l2", "") or "")
    prev_region = str(asset.get("region_path", "") or "全国")
    prev_persona = str(asset.get("persona", "") or cfg.get("persona", "HYBRID")).upper()
    if prev_persona not in PERSONA_OPTIONS:
        prev_persona = "HYBRID"
    prev_depth = str(asset.get("depth_level", "") or cfg.get("depth_level", "LV3")).upper()
    if prev_depth not in DEPTH_OPTIONS:
        prev_depth = "LV3"
    prev_tool = str(asset.get("target_tool", "") or cfg.get("target_tool", "DEEP_RESEARCH")).upper()
    if prev_tool not in TARGET_ENV_OPTIONS:
        prev_tool = "DEEP_RESEARCH"

    st.caption(
        f"前回基準日: `{prev_as_of or '不明'}` ｜ カテゴリー: `{cat_l1} ＞ {cat_l2}` ｜ "
        f"現行Rev: `Rev.{safe_int(asset.get('revision_no'), 1)}` → 次回: `Rev.{safe_int(asset.get('revision_no'), 1) + 1}`"
    )

    # 改定条件の柔軟調整
    rc1, rc2, rc3, rc4, rc5 = st.columns([1.0, 1.2, 1.0, 1.3, 1.3])
    new_base_date = rc1.text_input("新調査基準日", value=today_jst_str(), key=f"rev_bdate_{sel_rid}")
    new_persona = rc2.selectbox(
        "対象視点",
        options=list(PERSONA_OPTIONS.keys()),
        index=list(PERSONA_OPTIONS.keys()).index(prev_persona),
        format_func=lambda k: PERSONA_OPTIONS[k],
        key=f"rev_persona_{sel_rid}",
    )
    new_depth = rc3.selectbox(
        "分析深度",
        options=list(DEPTH_OPTIONS.keys()),
        index=list(DEPTH_OPTIONS.keys()).index(prev_depth),
        format_func=lambda k: DEPTH_OPTIONS[k],
        key=f"rev_depth_{sel_rid}",
    )
    new_region_path = rc4.text_input("対象地域", value=prev_region, key=f"rev_region_{sel_rid}")
    new_target_tool = rc5.selectbox(
        "想定実行環境",
        options=list(TARGET_ENV_OPTIONS.keys()),
        index=list(TARGET_ENV_OPTIONS.keys()).index(prev_tool),
        format_func=lambda k: TARGET_ENV_OPTIONS[k],
        key=f"rev_tool_{sel_rid}",
    )

    revision_notes = st.text_area(
        "追加・削除論点メモ（今回特に検証したい変化点・仮説・外したい旧論点）",
        placeholder="例：直近の日銀利上げ・米関税発動後の価格転嫁動向を追加検証し、旧版のコロナ融資論点は圧縮する",
        height=75,
        key=f"rev_notes_{sel_rid}",
    )

    # 前回以降の新着・前回使用済ソース抽出
    prev_used = _safe_parse_json(asset.get("used_sources_json"))
    extracted = extract_new_sources_since(
        hub_data=hub_data,
        category_l1=cat_l1,
        category_l2=cat_l2,
        region_path=new_region_path,
        prev_as_of_date=prev_as_of,
        prev_used_sources=prev_used if isinstance(prev_used, dict) else None,
    )
    docs_df = extracted["docs_df"]
    macros_df = extracted["macros_df"]

    new_doc_cnt = int(docs_df["is_new_since_prev"].sum()) if (not docs_df.empty and "is_new_since_prev" in docs_df.columns) else 0
    new_mac_cnt = int(macros_df["is_new_since_prev"].sum()) if (not macros_df.empty and "is_new_since_prev" in macros_df.columns) else 0
    st.info(
        f"前回基準日（{prev_as_of or '不明'}）以降の差分候補を抽出しました："
        f"資料候補 **{len(docs_df)}件**（うち 🆕新着 **{new_doc_cnt}件**）／"
        f"統計系列候補 **{len(macros_df)}件**（うち 🆕新着 **{new_mac_cnt}件**）"
    )

    # Notebook選択
    default_nbs = _extract_notebooks_from_asset(asset, categories_df)
    selected_nbs = st.multiselect(
        "参照するNotebookLM（4冊以上で自動的に分割精読リレー構成を設計）",
        options=ALL_REAL_NOTEBOOKS,
        default=default_nbs,
        key=f"rev_nbs_{sel_rid}",
    )

    # st.data_editor で資料選択
    selected_docs_df = pd.DataFrame()
    st.markdown("**📚 差し替え・追加参照資料の選択（`st.data_editor`）**")
    if not docs_df.empty:
        disp_docs = docs_df.head(30).copy().reset_index(drop=True)
        editor_df = pd.DataFrame({
            "選択": [
                bool(to_bool(r.get("is_new_since_prev", False)) or to_bool(r.get("was_used_prev", False)) or idx < 5)
                for idx, (_, r) in enumerate(disp_docs.iterrows())
            ],
            "新着/履歴": [
                " ".join(
                    b for b in (
                        "🆕前回以降の新着" if to_bool(r.get("is_new_since_prev", False)) else "",
                        "📌前回使用済" if to_bool(r.get("was_used_prev", False)) else "",
                    ) if b
                ) or "候補"
                for _, r in disp_docs.iterrows()
            ],
            "ティア": [
                ACCESS_TIER_META.get(str(r.get("access_tier", "")), {}).get("badge", str(r.get("access_tier", "")))
                for _, r in disp_docs.iterrows()
            ],
            "公表日": disp_docs["published_date"].astype(str).str[:10],
            "DB": disp_docs["db_id"].astype(str),
            "資料タイトル": disp_docs["title"].astype(str),
        })
        doc_sig = hashlib.sha1(
            "|".join(disp_docs["snapshot_id"].astype(str).tolist()).encode("utf-8")
        ).hexdigest()[:8]
        edited_docs = st.data_editor(
            editor_df,
            hide_index=True,
            use_container_width=True,
            disabled=["新着/履歴", "ティア", "公表日", "DB", "資料タイトル"],
            key=f"rev_doc_editor_{sel_rid}_{doc_sig}",
        )
        chosen_doc_mask = edited_docs["選択"].fillna(False).astype(bool).tolist()
        selected_docs_df = disp_docs.loc[chosen_doc_mask].copy()
    else:
        st.caption("該当するスナップショット資料候補がありません。")

    # st.data_editor でマクロ統計選択
    selected_macros_df = pd.DataFrame()
    st.markdown("**📊 差し替え・最新確認マクロ統計系列の選択（`st.data_editor`）**")
    if not macros_df.empty:
        disp_macs = macros_df.head(25).copy().reset_index(drop=True)
        m_editor_df = pd.DataFrame({
            "選択": [
                bool(to_bool(r.get("is_new_since_prev", False)) or to_bool(r.get("was_used_prev", False)) or idx < 6)
                for idx, (_, r) in enumerate(disp_macs.iterrows())
            ],
            "新着/履歴": [
                " ".join(
                    b for b in (
                        "🆕新着" if to_bool(r.get("is_new_since_prev", False)) else "",
                        "📌前回使用済" if to_bool(r.get("was_used_prev", False)) else "",
                    ) if b
                ) or "候補"
                for _, r in disp_macs.iterrows()
            ],
            "Series_ID": disp_macs["doc_or_series_id"].astype(str),
            "更新日": disp_macs["published_date"].astype(str).str[:10],
            "指標名": disp_macs["title"].astype(str),
            "最新値・メモ": disp_macs["key_metrics_note"].astype(str).str[:80],
        })
        mac_sig = hashlib.sha1(
            "|".join(disp_macs["snapshot_id"].astype(str).tolist()).encode("utf-8")
        ).hexdigest()[:8]
        edited_macs = st.data_editor(
            m_editor_df,
            hide_index=True,
            use_container_width=True,
            disabled=["新着/履歴", "Series_ID", "更新日", "指標名", "最新値・メモ"],
            key=f"rev_mac_editor_{sel_rid}_{mac_sig}",
        )
        chosen_mac_mask = edited_macs["選択"].fillna(False).astype(bool).tolist()
        selected_macros_df = disp_macs.loc[chosen_mac_mask].copy()
    else:
        st.caption("該当するマクロ統計候補がありません。")

    # アクションボタン2種（指令書生成 / タブ2へ条件フル引き継ぎ）
    ba1, ba2 = st.columns(2)
    with ba1:
        gen_btn = st.button(
            "🚀 リバイス＆差分比較指令書を生成",
            type="primary",
            use_container_width=True,
            key=f"btn_gen_rev_{sel_rid}",
        )
    with ba2:
        handoff_btn = st.button(
            "🛠️ タブ2へ条件フル引き継ぎ（3層スコープ詳細調整）",
            use_container_width=True,
            key=f"btn_handoff_tab2_{sel_rid}",
        )

    if handoff_btn:
        watch_series_str = ",".join(
            selected_macros_df["doc_or_series_id"].astype(str).tolist()[:8]
        ) if not selected_macros_df.empty else ""
        st.session_state["pending_builder_payload"] = {
            "signals": [],
            "diff_context": {
                "parent_history_id": str(asset.get("source_history_id") or sel_rid),
                "since_date": prev_as_of or "前回調査日",
                "parent_theme_title": str(asset.get("report_title", "")),
            },
            "override_persona": new_persona,
            "override_depth": new_depth,
            "override_target_tool": new_target_tool,
            "override_category_l1": cat_l1,
            "override_category_l2": cat_l2,
            "override_region_path": new_region_path,
            "override_notebooks": selected_nbs,
            "override_theme_title": f"【改定Rev.{safe_int(asset.get('revision_no'), 1) + 1}】{asset.get('report_title', '')}",
            "override_user_memo": (
                f"前回資産ID: {sel_rid}（{prev_as_of}時点）\n"
                f"前回結論要約: {asset.get('executive_summary', '')}\n"
                f"改定メモ: {revision_notes}"
            ).strip(),
            "override_watch_series": watch_series_str,
            "override_watch_keywords": str(asset.get("tags", "") or cat_l2),
        }
        st.session_state["_pending_nav_tab"] = "🛠️ タブ2：3層スコープ＆メタ指令書ビルダー"
        st.rerun()

    if gen_btn:
        res = build_asset_revise_prompt(
            asset_row=asset,
            new_base_date=new_base_date,
            new_persona=new_persona,
            new_depth=new_depth,
            new_region_path=new_region_path,
            new_target_tool=new_target_tool,
            selected_docs_df=selected_docs_df,
            selected_macros_df=selected_macros_df,
            selected_notebooks=selected_nbs,
            revision_notes=revision_notes,
        )
        st.session_state[f"asset_rev_result_{sel_rid}"] = res

    res = st.session_state.get(f"asset_rev_result_{sel_rid}")
    if res:
        st.divider()
        st.success(
            f"5層リバイス＆差分比較指令書を生成しました："
            f"**{res['char_count']:,}文字**（概算 **{res['est_tokens']:,}トークン**）｜"
            f"Notebook {res['notebook_count']}冊"
            + ("（自動分割リレー有効）" if res.get("notebook_relay_active") else "")
        )
        if res.get("preload_urls"):
            with st.expander(f"🟠 Tier 3 未同期・事前投入URL一覧（{len(res['preload_urls'])}件）", expanded=False):
                st.code("\n".join(res["preload_urls"]), language="text")

        with st.container(height=420):
            st.code(res["prompt"], language="markdown", wrap_lines=True)
        oc1, oc2, oc3 = st.columns(3)
        with oc1:
            st.download_button(
                "📥 リバイス指令書を .md ダウンロード",
                data=res["prompt"].encode("utf-8"),
                file_name=f"revise_{sel_rid}_Rev{res['next_revision_no']}_{new_base_date}.md",
                mime="text/markdown",
                use_container_width=True,
                key=f"dl_rev_md_{sel_rid}",
            )
        with oc2:
            if st.button("💾 05_Generation_History へ保存", use_container_width=True, key=f"save_rev_hist_{sel_rid}"):
                new_hid = build_history_id()
                ok, msg, _ = append_generation_history({
                    "history_id": new_hid,
                    "created_at": now_jst().strftime("%Y-%m-%d %H:%M:%S"),
                    "base_date": new_base_date,
                    "source_topic_id": "",
                    "parent_history_id": str(asset.get("source_history_id") or sel_rid),
                    "persona": new_persona,
                    "target_tool": new_target_tool,
                    "depth_level": new_depth,
                    "category_l1": cat_l1,
                    "category_l2": cat_l2,
                    "region_path": new_region_path,
                    "theme_title": f"【資産リバイスRev.{res['next_revision_no']}】{asset.get('report_title', '')}",
                    "selected_sources_json": {
                        "priority_notebooks": selected_nbs,
                        "layer1_ids": selected_docs_df["snapshot_id"].astype(str).tolist() if not selected_docs_df.empty else [],
                        "macro_ids": selected_macros_df["doc_or_series_id"].astype(str).tolist() if not selected_macros_df.empty else [],
                        "parent_report_id": sel_rid,
                    },
                    "generated_prompt": res["prompt"],
                    "notebook_preload_urls": "\n".join(res.get("preload_urls", [])),
                    "report_doc_url": "",
                    "next_review_date": (now_jst() + timedelta(days=30)).strftime("%Y-%m-%d"),
                    "memo": f"資産 {sel_rid}（Rev.{safe_int(asset.get('revision_no'), 1)}）からのリバイス指令書。{revision_notes}",
                    "output_kind": "ASSET_REVISE",
                    "watch_series_ids": ",".join(selected_macros_df["doc_or_series_id"].astype(str).tolist()[:8]) if not selected_macros_df.empty else "",
                    "watch_keywords": str(asset.get("tags", "") or cat_l2),
                })
                (st.success if ok else st.error)(msg)
        with oc3:
            if st.button(
                "📥 ③ 登録フォームへ改版メタをセットして移動",
                use_container_width=True,
                key=f"btn_prep_reg_rev_{sel_rid}",
            ):
                st.session_state["_pending_reg_revise_meta"] = {
                    "series_key": str(asset.get("series_key", "") or "").strip(),
                    "parent_report_id": sel_rid,
                    "revision_no": int(res["next_revision_no"]),
                    "source_history_id": str(asset.get("source_history_id", "") or "").strip(),
                    "report_title": str(asset.get("report_title", "") or "").strip(),
                    "category_l1": cat_l1,
                    "category_l2": cat_l2,
                    "region_path": new_region_path,
                    "persona": new_persona,
                    "depth_level": new_depth,
                    "target_tool": new_target_tool,
                }
                st.session_state["_pending_asset_subview"] = SUBVIEWS[2]
                st.rerun()


def _clear_register_form_state(include_paste: bool = False) -> None:
    """S-5: 登録フォーム用 reg_* キーを安全クリアする（reg_last_saved_info は保持）."""
    for k in list(st.session_state.keys()):
        if not k.startswith("reg_"):
            continue
        if k == "reg_last_saved_info":
            continue
        if not include_paste and k == "reg_raw_paste_area":
            continue
        del st.session_state[k]


def _apply_parsed_asset_to_form_state(parsed: Dict[str, Any], assets_df: pd.DataFrame) -> List[str]:
    """parse_asset_block() の結果を登録フォーム用 session_state へ反映し、既存シリーズ一致時は改版提案を返す.

    A-U2: ②から事前セットされた改版メタ（series_key / parent_report_id / revision_no / source_history_id）
    は、JSON側が空（または未指定）の場合に維持する。
    """
    notes: List[str] = []
    existing_sk = str(st.session_state.get("reg_series_key", "") or "").strip()
    existing_parent = str(st.session_state.get("reg_parent_report_id", "") or "").strip()
    existing_rev = safe_int(st.session_state.get("reg_revision_no"), 0)
    existing_shid = str(st.session_state.get("reg_source_history_id", "") or "").strip()

    title = str(parsed.get("report_title", "") or "").strip()
    cat_l2 = str(parsed.get("category_l2", "") or "").strip()
    series_key = (
        str(parsed.get("series_key", "") or "").strip()
        or existing_sk
        or (build_series_key(cat_l2, title) if (cat_l2 or title) else "")
    )

    parsed_rev = safe_int(parsed.get("revision_no"), 0)
    suggested_rev, suggested_parent, latest_row = _suggest_revision_for_series(assets_df, series_key)
    if latest_row is not None:
        rev_no = max(suggested_rev, parsed_rev, existing_rev)
        parent_id = (
            str(parsed.get("parent_report_id", "") or "").strip()
            or existing_parent
            or suggested_parent
        )
        notes.append(
            f"既存シリーズ `{series_key}` が見つかりました（最新: `{suggested_parent}` Rev.{suggested_rev - 1}）。"
            f"自動で **Rev.{rev_no}** および `parent_report_id={parent_id}` を提案セットしました。"
        )
    else:
        rev_no = parsed_rev if parsed_rev >= 1 else (existing_rev if existing_rev >= 1 else 1)
        parent_id = str(parsed.get("parent_report_id", "") or "").strip() or existing_parent

    source_history_id = str(parsed.get("source_history_id", "") or "").strip() or existing_shid

    st.session_state["reg_report_title"] = title
    st.session_state["reg_as_of_date"] = str(parsed.get("as_of_date", "") or today_jst_str())[:10]
    st.session_state["reg_category_l1"] = str(parsed.get("category_l1", "") or "")
    st.session_state["reg_category_l2"] = cat_l2
    st.session_state["reg_region_path"] = str(parsed.get("region_path", "") or "全国")
    st.session_state["reg_persona"] = parsed.get("persona", "HYBRID")
    st.session_state["reg_depth_level"] = parsed.get("depth_level", "LV2")
    st.session_state["reg_target_tool"] = parsed.get("target_tool", "DEEP_RESEARCH")
    st.session_state["reg_series_key"] = series_key
    st.session_state["reg_revision_no"] = rev_no
    st.session_state["reg_parent_report_id"] = parent_id
    st.session_state["reg_source_history_id"] = source_history_id
    st.session_state["reg_key_issues"] = str(parsed.get("key_issues", "") or "")
    st.session_state["reg_executive_summary"] = str(parsed.get("executive_summary", "") or "")
    st.session_state["reg_used_sources_json"] = str(parsed.get("used_sources_json", "{}") or "{}")
    st.session_state["reg_diff_from_prev"] = str(parsed.get("diff_from_prev", "") or "")
    st.session_state["reg_final_prompt_text"] = str(parsed.get("final_prompt_text", "") or "")
    st.session_state["reg_report_doc_url"] = str(parsed.get("report_doc_url", "") or "")
    st.session_state["reg_next_review_date"] = str(parsed.get("next_review_date", "") or "")[:10]
    st.session_state["reg_tags"] = str(parsed.get("tags", "") or "")
    return notes


def _render_subview_register(
    hub_data: Dict[str, pd.DataFrame],
    cfg: Dict[str, Any],
) -> None:
    """③ 1ペースト登録＆Google Docs自動保存."""
    st.markdown("### 📥 1ペースト資産登録 ＆ Google Docs 自動保存（経路B／経路Aフォールバック）")
    st.caption(CONFIDENTIALITY_NOTICE)

    assets_df = hub_data.get("assets", pd.DataFrame())
    categories_df = hub_data.get("categories", pd.DataFrame())

    # A-U2: ②リバイス結果からの改版メタ事前セット（ウィジェット描画前に安全反映）
    pending_rev_meta = st.session_state.pop("_pending_reg_revise_meta", None)
    if isinstance(pending_rev_meta, dict):
        st.session_state.pop("reg_last_saved_info", None)
        st.session_state["reg_series_key"] = str(pending_rev_meta.get("series_key", "") or "")
        st.session_state["reg_parent_report_id"] = str(pending_rev_meta.get("parent_report_id", "") or "")
        st.session_state["reg_revision_no"] = max(1, safe_int(pending_rev_meta.get("revision_no"), 1))
        st.session_state["reg_source_history_id"] = str(pending_rev_meta.get("source_history_id", "") or "")
        if pending_rev_meta.get("report_title"):
            st.session_state["reg_report_title"] = str(pending_rev_meta["report_title"])
        if pending_rev_meta.get("category_l1"):
            st.session_state["reg_category_l1"] = str(pending_rev_meta["category_l1"])
        if pending_rev_meta.get("category_l2"):
            st.session_state["reg_category_l2"] = str(pending_rev_meta["category_l2"])
        if pending_rev_meta.get("region_path"):
            st.session_state["reg_region_path"] = str(pending_rev_meta["region_path"])
        if pending_rev_meta.get("persona") in PERSONA_OPTIONS:
            st.session_state["reg_persona"] = pending_rev_meta["persona"]
        if pending_rev_meta.get("depth_level") in DEPTH_OPTIONS:
            st.session_state["reg_depth_level"] = pending_rev_meta["depth_level"]
        if pending_rev_meta.get("target_tool") in TARGET_ENV_OPTIONS:
            st.session_state["reg_target_tool"] = pending_rev_meta["target_tool"]
        st.session_state["reg_preset_rev_notice"] = (
            f"🔄 リバイス元 `{pending_rev_meta.get('parent_report_id', '')}` から改版メタ"
            f"（系列 `{pending_rev_meta.get('series_key', '')}` / Rev.{pending_rev_meta.get('revision_no', 1)}）を事前セットしました。"
            "AI出力のJSONを貼り付けて「自動読込」を実行すると、JSON側が空の項目はこの事前セット値を維持します。"
        )

    # S-5: 直前保存完了メッセージ（フォームクリア後に表示・二重送信防止）
    last_saved = st.session_state.get("reg_last_saved_info")
    if isinstance(last_saved, dict) and last_saved.get("msg"):
        st.success(last_saved["msg"])
        saved_url = str(last_saved.get("doc_url", "") or "").strip()
        if saved_url:
            saved_title = str(last_saved.get("doc_title", "") or saved_url)
            st.markdown(f"🔗 登録されたGoogle Doc: [{saved_title}]({saved_url})")

    preset_notice = st.session_state.get("reg_preset_rev_notice")
    if preset_notice:
        st.info(preset_notice)

    # 1. AI出力ブロック貼り付け＆自動読込
    raw_paste = st.text_area(
        f"AI出力末尾の `{ASSET_BLOCK_MARKER}` JSONブロック（またはレポート全文）を貼り付け",
        height=150,
        placeholder=f"{ASSET_BLOCK_MARKER}\n```json\n{{\n  \"report_title\": \"...\",\n  ...\n}}\n```",
        key="reg_raw_paste_area",
    )
    pc1, pc2 = st.columns([1.4, 2.6])
    with pc1:
        if st.button("🔍 自動読込（JSON抽出＆シリーズ照合）", type="primary", use_container_width=True, key="btn_parse_asset"):
            parsed, msgs = parse_asset_block(raw_paste)
            if parsed is None:
                for m in msgs:
                    st.error(m)
            else:
                st.session_state.pop("reg_last_saved_info", None)
                series_notes = _apply_parsed_asset_to_form_state(parsed, assets_df)
                # A-U1: マーカー直前に100字以上のレポート本文があれば自動分離転記（JSON単体貼付時は既存手入力を保護）
                extracted_body = extract_markdown_body_before_marker(raw_paste)
                body_note = ""
                if len(extracted_body) >= 100:
                    st.session_state["reg_markdown_body"] = extracted_body
                    body_note = (
                        f"📄 マーカー直前のレポート本文（{len(extracted_body):,}文字）を"
                        "『レポート本文（Markdown）』欄へ自動分離転記しました。"
                    )
                st.session_state["reg_parse_feedback"] = {
                    "ok": True,
                    "warnings": msgs,
                    "series_notes": series_notes,
                    "body_note": body_note,
                }
                st.rerun()
    with pc2:
        if st.button("🧹 フォームを初期状態へリセット", use_container_width=True, key="btn_reset_asset_form"):
            st.session_state.pop("reg_last_saved_info", None)
            _clear_register_form_state(include_paste=False)
            st.rerun()

    fb = st.session_state.get("reg_parse_feedback")
    if fb and fb.get("ok"):
        st.success("資産メタJSONを自動読込しました。下のフォームで内容を確認・必要に応じて編集してから保存してください。")
        if fb.get("body_note"):
            st.info(fb["body_note"])
        for sn in fb.get("series_notes", []):
            st.info(sn)
        for w in fb.get("warnings", []):
            st.warning(w)

    # デフォルト値初期化
    st.session_state.setdefault("reg_report_title", "")
    st.session_state.setdefault("reg_as_of_date", today_jst_str())
    st.session_state.setdefault("reg_category_l1", "")
    st.session_state.setdefault("reg_category_l2", "")
    st.session_state.setdefault("reg_region_path", "全国")
    st.session_state.setdefault("reg_persona", cfg.get("persona", "HYBRID"))
    st.session_state.setdefault("reg_depth_level", cfg.get("depth_level", "LV3"))
    st.session_state.setdefault("reg_target_tool", cfg.get("target_tool", "DEEP_RESEARCH"))
    st.session_state.setdefault("reg_series_key", "")
    st.session_state.setdefault("reg_revision_no", 1)
    st.session_state.setdefault("reg_parent_report_id", "")
    st.session_state.setdefault("reg_source_history_id", "")
    st.session_state.setdefault("reg_key_issues", "")
    st.session_state.setdefault("reg_executive_summary", "")
    st.session_state.setdefault("reg_used_sources_json", "{}")
    st.session_state.setdefault("reg_diff_from_prev", "")
    st.session_state.setdefault("reg_final_prompt_text", "")
    st.session_state.setdefault("reg_report_doc_url", "")
    st.session_state.setdefault("reg_next_review_date", (now_jst() + timedelta(days=90)).strftime("%Y-%m-%d"))
    st.session_state.setdefault("reg_tags", "")

    st.divider()
    st.markdown("#### ✍️ 登録内容の確認・手動編集フォーム（23列対応）")

    f1, f2, f3 = st.columns([2.4, 1.0, 1.0])
    report_title = f1.text_input("レポート件名（必須）", key="reg_report_title")
    as_of_date = f2.text_input("調査基準日（YYYY-MM-DD）", key="reg_as_of_date")
    next_review_date = f3.text_input("次回見直し予定日", key="reg_next_review_date")

    f4, f5, f6 = st.columns([1.2, 1.4, 1.4])
    category_l1 = f4.text_input("大分類（category_l1）", key="reg_category_l1")
    category_l2 = f5.text_input("中分類（category_l2）", key="reg_category_l2")
    region_path = f6.text_input("対象地域（region_path）", key="reg_region_path")

    f7, f8, f9 = st.columns(3)
    persona_keys = list(PERSONA_OPTIONS.keys())
    if st.session_state["reg_persona"] not in persona_keys:
        st.session_state["reg_persona"] = "HYBRID"
    persona = f7.selectbox(
        "対象視点（persona）",
        options=persona_keys,
        format_func=lambda k: PERSONA_OPTIONS[k],
        key="reg_persona",
    )
    depth_keys = list(DEPTH_OPTIONS.keys())
    if st.session_state["reg_depth_level"] not in depth_keys:
        st.session_state["reg_depth_level"] = "LV2"
    depth_level = f8.selectbox(
        "分析深度（depth_level）",
        options=depth_keys,
        format_func=lambda k: DEPTH_OPTIONS[k],
        key="reg_depth_level",
    )
    tool_keys = list(TARGET_ENV_OPTIONS.keys())
    if st.session_state["reg_target_tool"] not in tool_keys:
        st.session_state["reg_target_tool"] = "DEEP_RESEARCH"
    target_tool = f9.selectbox(
        "実行環境（target_tool）",
        options=tool_keys,
        format_func=lambda k: TARGET_ENV_OPTIONS[k],
        key="reg_target_tool",
    )

    # シリーズ自動提案プレビュー
    auto_sk = build_series_key(category_l2, report_title) if (category_l2 or report_title) else ""
    effective_sk = str(st.session_state.get("reg_series_key", "") or "").strip() or auto_sk
    sug_rev, sug_parent, sug_latest = _suggest_revision_for_series(assets_df, effective_sk)
    if sug_latest is not None and safe_int(st.session_state.get("reg_revision_no"), 1) < sug_rev:
        st.info(
            f"💡 既存シリーズ `{effective_sk}`（最新 `{sug_parent}` Rev.{sug_rev - 1}）と一致しました。"
            f"改版として登録する場合は Rev.{sug_rev}・親ID `{sug_parent}` を推奨します。"
        )

    s1, s2, s3, s4 = st.columns([1.4, 0.7, 1.3, 1.2])
    series_key = s1.text_input("シリーズキー（空欄時は自動生成）", placeholder=auto_sk or "自動採番", key="reg_series_key")
    revision_no = s2.number_input("Rev番号", min_value=1, max_value=999, step=1, key="reg_revision_no")
    parent_report_id = s3.text_input("親レポートID（改版時）", key="reg_parent_report_id")
    source_history_id = s4.text_input("元履歴ID（05_Generation_History）", key="reg_source_history_id")

    t1, t2 = st.columns(2)
    key_issues = t1.text_area("主要論点（key_issues）", height=100, key="reg_key_issues")
    executive_summary = t2.text_area("結論サマリー（executive_summary）", height=100, key="reg_executive_summary")

    u1, u2 = st.columns(2)
    diff_from_prev = u1.text_area("前回版からの差分要約（diff_from_prev）", height=80, key="reg_diff_from_prev")
    used_sources_json = u2.text_area("使用ソースJSON（used_sources_json）", height=80, key="reg_used_sources_json")

    final_prompt_text = st.text_area(
        "最終確定プロンプト全文（final_prompt_text・上限48,000字ガード付）",
        height=140,
        key="reg_final_prompt_text",
    )
    if len(final_prompt_text) > LIMITS["HISTORY_CELL_MAX_CHARS"]:
        st.warning(
            f"最終プロンプトが {len(final_prompt_text):,} 文字あり、保存時に48,000字で切り詰められます。"
        )

    m1, m2 = st.columns([1.8, 1.2])
    report_doc_url = m1.text_input(
        "既存 Google Doc / レポートURL（経路Aで直接登録する場合に入力）",
        placeholder="https://docs.google.com/document/d/...",
        key="reg_report_doc_url",
    )
    tags = m2.text_input("タグ（カンマ区切り）", key="reg_tags")
    supersede_parent = st.checkbox(
        "同一シリーズ／親レポートの既存 ACTIVE 版を自動的に SUPERSEDED（旧版）へ更新する",
        value=True,
        key="reg_supersede_parent",
    )

    # 経路B用：任意のレポートMarkdown本文
    st.divider()
    st.markdown("#### 📄 Google Docs 自動生成（経路B・任意） ＆ 台帳保存")
    pub_ready = is_doc_publisher_configured()
    cat_id_resolved = _lookup_cat_id(categories_df, category_l2)
    preview_doc_title = build_standard_doc_title(
        as_of_date=as_of_date,
        cat_id=cat_id_resolved,
        persona=persona,
        report_title=report_title,
        revision_no=int(revision_no),
    )
    st.caption(f"標準Docタイトルプレビュー: `{preview_doc_title}`（保存先フォルダID既定: `{DEFAULT_REPORT_ARCHIVE_FOLDER_ID}`）")

    markdown_body = st.text_area(
        "レポート本文（Markdown・経路B「Google Docs自動生成」を使う場合に貼り付け）",
        height=140,
        placeholder="# レポート本文（Markdown）...\n経路A（手動でGoogle Docsへ保存してURLを貼る場合）は空欄のままで問題ありません。",
        key="reg_markdown_body",
    )

    if not pub_ready:
        st.info(
            "ℹ️ 経路B（GAS Web App連携）は `.streamlit/secrets.toml` の `[publisher]` が未設定のため無効です。"
            "右側の **経路A「💾 URL指定で台帳保存」** をそのままご利用いただけます。"
        )

    def _build_asset_payload(resolved_report_id: str, resolved_doc_url: str) -> Dict[str, Any]:
        final_sk = str(series_key or "").strip() or build_series_key(category_l2, report_title)
        return {
            "report_id": resolved_report_id,
            "series_key": final_sk,
            "revision_no": int(revision_no),
            "parent_report_id": str(parent_report_id or "").strip(),
            "source_history_id": str(source_history_id or "").strip(),
            "created_at": now_jst().strftime("%Y-%m-%d %H:%M:%S"),
            "as_of_date": str(as_of_date or today_jst_str()).strip()[:10],
            "report_title": str(report_title or "").strip(),
            "category_l1": str(category_l1 or "").strip(),
            "category_l2": str(category_l2 or "").strip(),
            "region_path": str(region_path or "全国").strip() or "全国",
            "persona": persona,
            "depth_level": depth_level,
            "target_tool": target_tool,
            "key_issues": str(key_issues or "").strip(),
            "executive_summary": str(executive_summary or "").strip(),
            "used_sources_json": str(used_sources_json or "{}").strip() or "{}",
            "diff_from_prev": str(diff_from_prev or "").strip(),
            "final_prompt_text": str(final_prompt_text or "").strip(),
            "report_doc_url": str(resolved_doc_url or "").strip(),
            "status": "ACTIVE",
            "next_review_date": str(next_review_date or "").strip()[:10],
            "tags": str(tags or "").strip(),
        }

    bc1, bc2 = st.columns(2)
    with bc1:
        btn_path_b = st.button(
            "📄 Google Docs自動生成＋台帳保存（経路B）",
            type="primary" if pub_ready else "secondary",
            disabled=not pub_ready,
            use_container_width=True,
            key="btn_save_path_b",
        )
    with bc2:
        btn_path_a = st.button(
            "💾 URL指定で台帳保存（経路A）",
            type="primary" if not pub_ready else "secondary",
            use_container_width=True,
            key="btn_save_path_a",
        )

    if btn_path_b:
        if not str(report_title or "").strip():
            st.error("レポート件名（必須）を入力してください。")
        elif not str(markdown_body or "").strip():
            st.error("経路BでGoogle Docを自動生成するには、レポート本文（Markdown）を貼り付けてください。")
        else:
            new_rid = build_report_id()
            meta_header = {
                "report_id": new_rid,
                "series_key": str(series_key or "").strip() or build_series_key(category_l2, report_title),
                "revision_no": int(revision_no),
                "as_of_date": str(as_of_date or today_jst_str())[:10],
                "category_l1": category_l1,
                "category_l2": category_l2,
                "region_path": region_path,
                "persona": persona,
                "depth_level": depth_level,
                "tags": tags,
            }
            with st.spinner("GAS Web App 経由で Google Doc を生成中..."):
                pub_ok, pub_msg, pub_data = publish_report_to_google_doc(
                    doc_title=preview_doc_title,
                    meta_header=meta_header,
                    markdown_body=markdown_body,
                    report_id=new_rid,
                )
            if not pub_ok:
                st.error(pub_msg)
                st.warning(
                    "👉 フォールバック案内：手動でGoogle Docsへレポートを作成し、URLを上部の『既存 Google Doc / レポートURL』欄へ貼ったうえで、"
                    "右側の **「💾 URL指定で台帳保存（経路A）」** を押してください（フォーム入力内容は保持されています）。"
                )
            else:
                created_url = str(pub_data.get("doc_url", "") or "").strip()
                payload = _build_asset_payload(new_rid, created_url)
                ok, msg, _ = append_report_asset(payload, supersede_parent=supersede_parent)
                if ok:
                    st.session_state["reg_last_saved_info"] = {
                        "report_id": new_rid,
                        "doc_url": created_url,
                        "doc_title": preview_doc_title,
                        "msg": f"{pub_msg}\n\n{msg}",
                    }
                    _clear_register_form_state(include_paste=True)
                    st.rerun()
                else:
                    st.error(f"Google Docは作成されましたが、台帳保存に失敗しました: {msg}")
                    if created_url:
                        st.warning("作成済み Google Doc URL をコピーし、経路Aから台帳のみ登録してください：")
                        st.code(created_url, language="text")

    if btn_path_a:
        if not str(report_title or "").strip():
            st.error("レポート件名（必須）を入力してください。")
        else:
            new_rid = build_report_id()
            payload = _build_asset_payload(new_rid, report_doc_url)
            ok, msg, _ = append_report_asset(payload, supersede_parent=supersede_parent)
            if ok:
                st.session_state["reg_last_saved_info"] = {
                    "report_id": new_rid,
                    "doc_url": str(report_doc_url or "").strip(),
                    "doc_title": preview_doc_title,
                    "msg": msg,
                }
                _clear_register_form_state(include_paste=True)
                st.rerun()
            else:
                st.error(msg)


def render_tab_assets(hub_data: Dict[str, pd.DataFrame], cfg: Dict[str, Any]) -> None:
    """タブ4：レポート＆最終プロンプト資産庫 全体を描画する."""
    st.subheader("📚 レポート＆最終プロンプト資産庫（08_Report_Asset_Ledger）")

    # サブビュー間のプログラマティック遷移（ウィジェット描画前に反映）
    pending_sv = st.session_state.pop("_pending_asset_subview", None)
    if pending_sv in SUBVIEWS:
        st.session_state["asset_active_subview"] = pending_sv

    active_sv = single_pill_selector(
        "資産庫モード切替",
        options=SUBVIEWS,
        key="asset_active_subview",
        label_visibility="collapsed",
    )
    st.divider()

    assets_df = hub_data.get("assets", pd.DataFrame())
    categories_df = hub_data.get("categories", pd.DataFrame())

    if active_sv == SUBVIEWS[0]:
        _render_subview_browse(assets_df, categories_df)
    elif active_sv == SUBVIEWS[1]:
        _render_subview_revise(hub_data, cfg)
    else:
        _render_subview_register(hub_data, cfg)
