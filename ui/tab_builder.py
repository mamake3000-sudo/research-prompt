"""タブ2：調査対象絞り込み＆3層スコープ・6層メタ指令書ビルダー（階層直感選択・テーブル選択・API消費ゼロ）."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List, Optional, Set

import pandas as pd
import streamlit as st

from config import (
    ACCESS_TIER_META,
    ALL_REAL_NOTEBOOKS,
    LIMITS,
    NOTEBOOK_GROUPS,
    QUICK_REGION_PRESETS,
    now_jst,
    parse_csv_tokens,
    to_bool,
    today_jst_str,
)
from services.db_router import (
    collect_notebook_candidates,
    parse_region_scope_to_3tier,
    route_three_layer_sources,
)
from services.meta_prompt_engine import (
    build_six_layer_meta_instruction,
    plan_notebook_relay_phases,
)
from services.sheets_client import (
    append_generation_history,
    batch_mark_topics_used,
    build_history_id,
)
from ui.widgets import single_pill_selector


def _infer_quick_region_id(use_region: bool, l1: str, l2: str, l3: str) -> str:
    """現在の3階層地域状態から対応するクイックプリセットIDを判定する."""
    if not use_region or l2 in ("", "全国"):
        return "ALL"
    for p in QUICK_REGION_PRESETS:
        if p["id"] in ("ALL", "CUSTOM"):
            continue
        if p["l1"] == l1 and p["l2"] == l2 and p["l3"] == l3:
            return p["id"]
    return "CUSTOM"


def _sync_nb_checkbox_states(selected_nbs: List[str]) -> None:
    """NotebookLM 4系統チェックボックス群の表示状態を bld_selected_notebooks と完全同期する."""
    sel_set = set(selected_nbs)
    for idx, nb in enumerate(ALL_REAL_NOTEBOOKS):
        st.session_state[f"nb_chk_{idx}"] = nb in sel_set


def _on_toggle_nb_checkbox(nb_name: str, chk_key: str) -> None:
    """Notebook個別チェックボックス変更時の即時同期コールバック."""
    checked = bool(st.session_state.get(chk_key, False))
    cur = list(st.session_state.get("bld_selected_notebooks", []))
    if checked and nb_name not in cur:
        cur.append(nb_name)
    elif not checked and nb_name in cur:
        cur.remove(nb_name)
    st.session_state["bld_selected_notebooks"] = cur


def _apply_pending_builder_payload_before_widgets(
    categories_df: pd.DataFrame,
    regions_df: pd.DataFrame,
) -> None:
    """全ウィジェット描画前にタブ1・タブ3からの引継データを session_state へ安全反映する（A-3・S-5対応）."""
    payload = st.session_state.pop("pending_builder_payload", None)
    if not payload:
        return

    # A-3修正: 新規引継時は前回の生成結果・メモをクリアして誤コピー・誤保存を防止
    st.session_state["last_builder_result"] = None
    st.session_state["bld_user_memo"] = str(payload.get("override_user_memo", "") or "")
    st.session_state["bld_save_memo"] = ""

    signals: List[Dict[str, Any]] = payload.get("signals", [])
    st.session_state["builder_basket_signals"] = signals
    st.session_state["builder_diff_context"] = payload.get("diff_context")

    cat_l1 = str(payload.get("override_category_l1") or (signals[0].get("category_l1", "") if signals else "")).strip()
    cat_l2 = str(payload.get("override_category_l2") or (signals[0].get("category_l2", "") if signals else "")).strip()

    if categories_df is not None and not categories_df.empty and cat_l1:
        valid_l1 = categories_df["category_l1"].astype(str).unique().tolist()
        if cat_l1 in valid_l1:
            st.session_state["bld_cat_l1"] = cat_l1
            valid_l2 = categories_df[categories_df["category_l1"].astype(str) == cat_l1]["category_l2"].astype(str).tolist()
            if cat_l2 in valid_l2:
                st.session_state["bld_cat_l2"] = cat_l2

    # テーマ件名
    if payload.get("override_theme_title"):
        st.session_state["bld_theme_title"] = str(payload["override_theme_title"]).strip()
    elif len(signals) == 1:
        st.session_state["bld_theme_title"] = str(signals[0].get("title", "")).strip()
    elif len(signals) > 1:
        cats_joined = " × ".join(
            dict.fromkeys(str(s.get("category_l2", "")).strip() for s in signals if str(s.get("category_l2", "")).strip())
        )
        st.session_state["bld_theme_title"] = f"{cats_joined} 複合検証（選択シグナル{len(signals)}件統合）"

    # 地域3階層自動復元
    reg_scope = str(payload.get("override_region_path") or (signals[0].get("region_scope", "") if signals else "")).strip()
    l1_area, l2_pref, l3_dist = parse_region_scope_to_3tier(reg_scope, regions_df)
    st.session_state["bld_reg_l1"] = l1_area
    st.session_state["bld_reg_l2"] = l2_pref
    st.session_state["bld_reg_l3"] = l3_dist
    use_reg = l2_pref not in ("全国", "")
    st.session_state["bld_use_region"] = use_reg
    st.session_state["bld_reg_quick"] = _infer_quick_region_id(use_reg, l1_area, l2_pref, l3_dist)

    # Notebook上書き（タブ3・タブ4引継時: S-3 0冊[]指定も正しく反映）
    if "override_notebooks" in payload:
        raw_nbs = payload.get("override_notebooks") or []
        nbs = [n for n in raw_nbs if n in ALL_REAL_NOTEBOOKS]
        st.session_state["bld_selected_notebooks"] = nbs
        _sync_nb_checkbox_states(nbs)
        st.session_state["_keep_override_nbs_once"] = True

    # 監視トリガー初期値
    if payload.get("override_watch_series") is not None:
        st.session_state["bld_watch_series"] = str(payload["override_watch_series"])
    else:
        macro_codes: List[str] = []
        for s in signals:
            for mc in parse_csv_tokens(s.get("matched_macro_codes")):
                if mc not in macro_codes:
                    macro_codes.append(mc)
        st.session_state["bld_watch_series"] = ",".join(macro_codes[:8])

    if payload.get("override_watch_keywords") is not None:
        st.session_state["bld_watch_keywords"] = str(payload["override_watch_keywords"])
    else:
        st.session_state["bld_watch_keywords"] = ",".join(
            dict.fromkeys(str(s.get("category_l2", "")).strip() for s in signals if str(s.get("category_l2", "")).strip())
        )


def _format_doc_option_label(doc: Dict[str, Any]) -> str:
    tier = str(doc.get("access_tier", "NOTEBOOK_READY"))
    meta = ACCESS_TIER_META.get(tier, {"emoji": "⚪", "badge": f"[{tier}]"})
    pub = str(doc.get("published_date", "") or "-")[:10]
    title = str(doc.get("title", ""))[:65]
    return f"{meta['emoji']}{meta['badge']} [{doc.get('db_id', '')}] {title} ({pub})"


def _render_doc_table_selector(
    pool: List[Dict[str, Any]],
    key_prefix: str,
    default_take: int,
    ctx_sig: str,
    score_col_key: str,
) -> List[Dict[str, Any]]:
    """S-4修正＋UI改善③: 3層スコープ資料を視認性の高いチェックボックス付きテーブルで選択する（0件解除・コンテキスト連動対応）."""
    if not pool:
        st.caption("自動一致する候補がありません。")
        return []

    sel_state_key = f"doc_sel_set_{key_prefix}"
    sig_state_key = f"doc_ctx_sig_{key_prefix}"
    ver_state_key = f"doc_tbl_ver_{key_prefix}"

    pool_ids = [str(d["snapshot_id"]) for d in pool]
    pool_id_set = set(pool_ids)

    # コンテキスト（カテゴリー・バスケット・NB）が変わった時のみ推奨上位で初期化
    if st.session_state.get(sig_state_key) != ctx_sig or sel_state_key not in st.session_state:
        st.session_state[sel_state_key] = set(pool_ids[:default_take])
        st.session_state[sig_state_key] = ctx_sig
        st.session_state[ver_state_key] = st.session_state.get(ver_state_key, 0) + 1
    else:
        # 同一コンテキスト内ではユーザーの0件解除を含め手動選択をそのまま保持（候補から消えたIDのみ除去）
        st.session_state[sel_state_key] = {sid for sid in st.session_state[sel_state_key] if sid in pool_id_set}

    cur_sel: Set[str] = st.session_state[sel_state_key]

    # 一括全選択／全解除クイックボタン
    bc1, bc2, bc3 = st.columns([1.1, 1.1, 3.8])
    if bc1.button("☑ すべて選択", key=f"btn_all_{key_prefix}", use_container_width=True):
        st.session_state[sel_state_key] = set(pool_ids)
        st.session_state[ver_state_key] = st.session_state.get(ver_state_key, 0) + 1
        st.rerun()
    if bc2.button("☐ すべて解除 (0件)", key=f"btn_none_{key_prefix}", use_container_width=True):
        st.session_state[sel_state_key] = set()
        st.session_state[ver_state_key] = st.session_state.get(ver_state_key, 0) + 1
        st.rerun()
    bc3.caption(f"現在 **{len(cur_sel)} / {len(pool)}件** を指令書へ組み込み中")

    rows_data = []
    for d in pool:
        sid = str(d["snapshot_id"])
        tier = str(d.get("access_tier", "NOTEBOOK_READY"))
        tmeta = ACCESS_TIER_META.get(tier, {"emoji": "⚪", "badge": f"[{tier}]"})
        rows_data.append({
            "選択": sid in cur_sel,
            "ティア": f"{tmeta['emoji']} {tmeta['badge']}",
            "DB": str(d.get("db_id", "")),
            "タイトル / 指標名": str(d.get("title", "")),
            "公表日": str(d.get("published_date", "") or "-")[:10],
            "適合": int(d.get(score_col_key, 0)),
            "_sid": sid,
        })

    df_view = pd.DataFrame(rows_data)
    editor_ver = st.session_state.get(ver_state_key, 0)
    edited_df = st.data_editor(
        df_view[["選択", "ティア", "DB", "タイトル / 指標名", "公表日", "適合"]],
        hide_index=True,
        use_container_width=True,
        disabled=["ティア", "DB", "タイトル / 指標名", "公表日", "適合"],
        column_config={
            "選択": st.column_config.CheckboxColumn("選択", width="small"),
            "ティア": st.column_config.TextColumn("ティア", width="small"),
            "DB": st.column_config.TextColumn("DB", width="small"),
            "タイトル / 指標名": st.column_config.TextColumn("タイトル / 指標名", width="large"),
            "公表日": st.column_config.TextColumn("公表日", width="small"),
            "適合": st.column_config.NumberColumn("適合", format="%d", width="small"),
        },
        key=f"de_{key_prefix}_v{editor_ver}",
    )

    new_sel_ids = {
        df_view.iloc[i]["_sid"]
        for i in range(len(edited_df))
        if bool(edited_df.iloc[i]["選択"])
    }
    st.session_state[sel_state_key] = new_sel_ids
    id_map = {str(d["snapshot_id"]): d for d in pool}
    return [id_map[sid] for sid in pool_ids if sid in new_sel_ids]


def render_tab_builder(hub_data: Dict[str, pd.DataFrame], cfg: Dict[str, Any]) -> None:
    """タブ2全体を描画する."""
    categories_df = hub_data.get("categories", pd.DataFrame())
    regions_df = hub_data.get("regions", pd.DataFrame())
    snapshot_df = hub_data.get("snapshot", pd.DataFrame())
    registry_df = hub_data.get("registry", pd.DataFrame())
    templates_df = hub_data.get("templates", pd.DataFrame())

    active_cats = (
        categories_df[categories_df["is_active"].apply(to_bool)].copy()
        if categories_df is not None and not categories_df.empty and "is_active" in categories_df.columns
        else pd.DataFrame()
    )
    active_regs = (
        regions_df[regions_df["is_active"].apply(to_bool)].copy()
        if regions_df is not None and not regions_df.empty and "is_active" in regions_df.columns
        else pd.DataFrame()
    )

    # 【重要】ウィジェット描画前に引継状態を適用
    _apply_pending_builder_payload_before_widgets(active_cats, active_regs)

    st.subheader("🛠️ 調査対象絞り込み ＆ 3層スコープ・メタ指令書ビルダー")

    # バスケット引継シグナル表示＆個別解除
    basket_signals: List[Dict[str, Any]] = list(st.session_state.get("builder_basket_signals", []))
    diff_context: Optional[Dict[str, Any]] = st.session_state.get("builder_diff_context")

    if diff_context:
        dc1, dc2 = st.columns([4, 1])
        dc1.info(
            f"🔄 **定点観測・差分モード稼働中**：前回調査 `{diff_context.get('parent_history_id', '')}`"
            f"（基準日: {diff_context.get('since_date', '')}）からの変化点抽出が有効です。"
        )
        if dc2.button("定点モード解除", key="clear_diff_mode", use_container_width=True):
            st.session_state["builder_diff_context"] = None
            st.rerun()

    if basket_signals:
        with st.expander(f"🧺 選択中バスケット・シグナル（{len(basket_signals)}件掛け合わせ）", expanded=True):
            for idx, sig in enumerate(basket_signals):
                sc1, sc2 = st.columns([9, 1])
                sc1.markdown(f"- **{sig.get('title', '')}** (`{sig.get('origin_type', '')}` / `{sig.get('category_l2', '')}`)")
                if sc2.button("✖", key=f"rm_basket_{idx}_{sig.get('topic_id', idx)}"):
                    basket_signals.pop(idx)
                    st.session_state["builder_basket_signals"] = basket_signals
                    st.rerun()

    # ------------------------------------------------------------------
    # Step A：テーマ・カテゴリー・切り口（UI改善①: 2階層ピル選択）
    # ------------------------------------------------------------------
    with st.container(border=True):
        st.markdown("#### Step A. テーマ・カテゴリー・仮説設定（2階層ドリルダウン）")
        selected_cat_row: Optional[Dict[str, Any]] = None
        cat_l1 = ""
        cat_l2 = ""
        angle = ""

        if not active_cats.empty:
            l1_list = list(dict.fromkeys(active_cats["category_l1"].astype(str).tolist()))
            cat_l1 = single_pill_selector("1️⃣ 大分類（6領域）", options=l1_list, key="bld_cat_l1")

            sub_l2_df = active_cats[active_cats["category_l1"].astype(str) == cat_l1]
            l2_list = sub_l2_df["category_l2"].astype(str).tolist()
            cat_l2 = single_pill_selector(f"2️⃣ 中分類（{cat_l1} 配下）", options=l2_list, key="bld_cat_l2")

            cat_match = sub_l2_df[sub_l2_df["category_l2"].astype(str) == cat_l2]
            if not cat_match.empty:
                selected_cat_row = cat_match.iloc[0].to_dict()
                angle_opts = [a.strip() for a in str(selected_cat_row.get("angle_options", "")).split("|") if a.strip()]
                angle_opts.append("自由記述 / 総合分析")
                angle = single_pill_selector("3️⃣ 主な切り口", options=angle_opts, key="bld_angle")
        else:
            st.warning("03_Category_Master が空です。先に GAS のセットアップを実行してください。")

        t_c1, t_c2 = st.columns([1.2, 1.0])
        theme_title = t_c1.text_input(
            "調査テーマ件名（空欄時はカテゴリー×切り口から自動設定）",
            key="bld_theme_title",
            placeholder="例：日銀追加利上げと米国関税が静岡県西部・自動車部品中小企業の資金繰りに与える影響",
        )
        user_memo = t_c2.text_area(
            "検証したい仮説・背景・面談/投資メモ（任意・固有名詞は一般化）",
            key="bld_user_memo",
            height=78,
            placeholder="例：売上10億円規模Tier2企業の粗利・借入返済耐性を点検したい",
        )

    # ------------------------------------------------------------------
    # Step B：地域3階層コンテキスト（UI改善①: クイック地域チップ＋3段カスケード）
    # ------------------------------------------------------------------
    with st.container(border=True):
        region_rec = bool(selected_cat_row and to_bool(selected_cat_row.get("region_filter_recommended", False)))
        st.markdown(
            "#### Step B. 地域3階層コンテキスト設定"
            + ("　⭐ *このカテゴリーでは地域指定の併用を推奨*" if region_rec else "（任意）")
        )

        # プリセット初期化（シーンプリセットで bld_use_region が変更された場合も同期）
        if "bld_reg_quick" not in st.session_state:
            init_use = bool(st.session_state.get("bld_use_region", region_rec))
            st.session_state["bld_reg_quick"] = "ENSHU" if init_use else "ALL"
        elif st.session_state.pop("_sync_region_quick_from_preset", False):
            st.session_state["bld_reg_quick"] = "ENSHU" if st.session_state.get("bld_use_region") else "ALL"

        qp_ids = [p["id"] for p in QUICK_REGION_PRESETS]
        qp_labels = {p["id"]: p["label"] for p in QUICK_REGION_PRESETS}
        quick_reg_id = single_pill_selector(
            "クイック地域選択",
            options=qp_ids,
            key="bld_reg_quick",
            format_func=lambda pid: qp_labels[pid],
            label_visibility="collapsed",
        )

        region_meta: Optional[Dict[str, Any]] = None
        include_region_details = True
        region_path_str = "全国"

        if quick_reg_id == "ALL" or active_regs.empty:
            st.session_state["bld_use_region"] = False
            st.session_state["active_region_meta"] = None
        else:
            st.session_state["bld_use_region"] = True
            # 地方区分選択肢から「全国」を除外して矛盾を排除（S-7: 空候補時は全国へ安全フォールバック）
            non_all_regs = active_regs[active_regs["region_l1_area"].astype(str) != "全国"]
            sub_rm = pd.DataFrame()
            if non_all_regs.empty:
                st.warning("地域マスタに「全国」以外の有効な地域データがないため、全国へフォールバックしました。")
                st.session_state["bld_use_region"] = False
                st.session_state["active_region_meta"] = None
            elif quick_reg_id != "CUSTOM":
                p_obj = next(p for p in QUICK_REGION_PRESETS if p["id"] == quick_reg_id)
                reg_l1, reg_l2, reg_l3 = p_obj["l1"], p_obj["l2"], p_obj["l3"]
                sub_rm = non_all_regs[
                    (non_all_regs["region_l1_area"].astype(str) == reg_l1)
                    & (non_all_regs["region_l2_pref"].astype(str) == reg_l2)
                    & (non_all_regs["region_l3_district"].astype(str) == reg_l3)
                ]
            else:
                l1_areas = [x for x in dict.fromkeys(non_all_regs["region_l1_area"].astype(str).tolist()) if x.strip()]
                if not l1_areas:
                    st.warning("地方区分候補が空のため、全国へフォールバックしました。")
                    st.session_state["bld_use_region"] = False
                    st.session_state["active_region_meta"] = None
                else:
                    r_c1, r_c2, r_c3 = st.columns(3)
                    if st.session_state.get("bld_reg_l1") not in l1_areas:
                        st.session_state["bld_reg_l1"] = "中部" if "中部" in l1_areas else l1_areas[0]
                    reg_l1 = r_c1.selectbox("① 地方区分", options=l1_areas, key="bld_reg_l1")

                    sub_pref = non_all_regs[non_all_regs["region_l1_area"].astype(str) == reg_l1]
                    l2_prefs = [x for x in dict.fromkeys(sub_pref["region_l2_pref"].astype(str).tolist()) if x.strip()]
                    if not l2_prefs:
                        st.warning("都道府県候補が空のため、全国へフォールバックしました。")
                        st.session_state["bld_use_region"] = False
                        st.session_state["active_region_meta"] = None
                    else:
                        if st.session_state.get("bld_reg_l2") not in l2_prefs:
                            st.session_state["bld_reg_l2"] = "静岡県" if "静岡県" in l2_prefs else l2_prefs[0]
                        reg_l2 = r_c2.selectbox("② 都道府県", options=l2_prefs, key="bld_reg_l2")

                        sub_dist = sub_pref[sub_pref["region_l2_pref"].astype(str) == reg_l2]
                        l3_dists = [x for x in dict.fromkeys(sub_dist["region_l3_district"].astype(str).tolist()) if x.strip()]
                        if not l3_dists:
                            st.warning("県内地区区分候補が空のため、全国へフォールバックしました。")
                            st.session_state["bld_use_region"] = False
                            st.session_state["active_region_meta"] = None
                        else:
                            if st.session_state.get("bld_reg_l3") not in l3_dists:
                                default_d = next((d for d in l3_dists if "西部" in d), l3_dists[0])
                                st.session_state["bld_reg_l3"] = default_d
                            reg_l3 = r_c3.selectbox("③ 県内地区区分", options=l3_dists, key="bld_reg_l3")
                            sub_rm = sub_dist[sub_dist["region_l3_district"].astype(str) == reg_l3]

            if not sub_rm.empty:
                region_meta = sub_rm.iloc[0].to_dict()
                region_path_str = f"{region_meta['region_l1_area']}/{region_meta['region_l2_pref']}/{region_meta['region_l3_district']}"
                st.session_state["active_region_meta"] = region_meta
                include_region_details = st.checkbox(
                    f"主要自治体・主要産業・地域統計キーワードを自動注入（{str(region_meta.get('key_industries', ''))[:65]}…）",
                    value=True,
                    key="bld_inc_reg_detail",
                )

    # ------------------------------------------------------------------
    # Step C：NotebookLM 24冊 4系統階層マトリクス ＆ 3層スコープテーブル選択
    # ------------------------------------------------------------------
    with st.container(border=True):
        st.markdown("#### Step C. 参照NotebookLM（4系統×6冊・全24冊自由選択）＆ 保有DB 3層スコープ")

        nb_bundle = collect_notebook_candidates(
            selected_cat_row=selected_cat_row,
            basket_signals=basket_signals,
            categories_df=active_cats,
            snapshot_df=snapshot_df,
        )
        all_nb_options = nb_bundle["all_notebooks"]
        rec_nbs = [n for n in nb_bundle["recommended_notebooks"] if n in all_nb_options]
        cross_nbs = [n for n in nb_bundle["cross_notebooks"] if n in all_nb_options]
        rec_nb_set = set(rec_nbs)
        cross_nb_set = set(cross_nbs)

        basket_sig_ids = ",".join(str(s.get("topic_id", "")) for s in basket_signals)
        nb_ctx_sig = f"{cat_l1}|{cat_l2}|{basket_sig_ids}"

        # 遅延アクション反映（推奨リセット / 隣接NB追加 / 系統一括ON・OFF）
        pending_nb_action = st.session_state.pop("_pending_nb_action", None)
        keep_override = bool(st.session_state.pop("_keep_override_nbs_once", False))

        if pending_nb_action == "reset_rec":
            st.session_state["bld_selected_notebooks"] = list(rec_nbs)
            st.session_state["_last_nb_ctx_sig"] = nb_ctx_sig
            _sync_nb_checkbox_states(st.session_state["bld_selected_notebooks"])
        elif pending_nb_action == "add_cross":
            cur_list = list(st.session_state.get("bld_selected_notebooks", rec_nbs))
            for cn in cross_nbs:
                if cn not in cur_list:
                    cur_list.append(cn)
            st.session_state["bld_selected_notebooks"] = cur_list
            st.session_state["_last_nb_ctx_sig"] = nb_ctx_sig
            _sync_nb_checkbox_states(cur_list)
        elif pending_nb_action == "clear_all":
            st.session_state["bld_selected_notebooks"] = []
            st.session_state["_last_nb_ctx_sig"] = nb_ctx_sig
            _sync_nb_checkbox_states([])
        elif isinstance(pending_nb_action, tuple) and pending_nb_action[0] == "toggle_group":
            grp_name = pending_nb_action[1]
            grp_items = NOTEBOOK_GROUPS.get(grp_name, [])
            cur_list = list(st.session_state.get("bld_selected_notebooks", []))
            if all(nb in cur_list for nb in grp_items):
                cur_list = [nb for nb in cur_list if nb not in grp_items]
            else:
                for nb in grp_items:
                    if nb not in cur_list:
                        cur_list.append(nb)
            st.session_state["bld_selected_notebooks"] = cur_list
            _sync_nb_checkbox_states(cur_list)
        elif keep_override:
            st.session_state["_last_nb_ctx_sig"] = nb_ctx_sig
            _sync_nb_checkbox_states(st.session_state.get("bld_selected_notebooks", []))
        elif st.session_state.get("_last_nb_ctx_sig") != nb_ctx_sig or "bld_selected_notebooks" not in st.session_state:
            st.session_state["bld_selected_notebooks"] = list(rec_nbs)
            st.session_state["_last_nb_ctx_sig"] = nb_ctx_sig
            _sync_nb_checkbox_states(st.session_state["bld_selected_notebooks"])
        else:
            st.session_state["bld_selected_notebooks"] = [
                n for n in st.session_state.get("bld_selected_notebooks", []) if n in all_nb_options
            ]
            if "nb_chk_0" not in st.session_state:
                _sync_nb_checkbox_states(st.session_state["bld_selected_notebooks"])

        priority_notebooks: List[str] = list(st.session_state.get("bld_selected_notebooks", []))

        # クイック操作バー
        nb_b1, nb_b2, nb_b3 = st.columns([1.4, 1.0, 0.8])
        with nb_b1:
            if cross_nbs:
                if st.button(f"➕ 隣接カテゴリー推奨NBも追加（+{len(cross_nbs)}冊）", key="btn_add_cross_nbs", use_container_width=True):
                    st.session_state["_pending_nb_action"] = "add_cross"
                    st.rerun()
            else:
                st.caption("⭐＝現在カテゴリーの推奨Notebook")
        with nb_b2:
            if st.button("🔄 推奨セットへ戻す", key="btn_reset_rec_nbs", use_container_width=True):
                st.session_state["_pending_nb_action"] = "reset_rec"
                st.rerun()
        with nb_b3:
            if st.button("☐ 全解除", key="btn_clear_nbs", use_container_width=True):
                st.session_state["_pending_nb_action"] = "clear_all"
                st.rerun()

        # 4系統マトリクス（2列×2段で見やすく配置）
        group_items = list(NOTEBOOK_GROUPS.items())
        for row_start in (0, 2):
            g_cols = st.columns(2)
            for col_idx, (grp_name, grp_nbs) in enumerate(group_items[row_start : row_start + 2]):
                with g_cols[col_idx]:
                    sel_in_grp = sum(1 for nb in grp_nbs if nb in priority_notebooks)
                    with st.container(border=True):
                        gh1, gh2 = st.columns([3.2, 1.3])
                        gh1.markdown(f"**{grp_name}** (`{sel_in_grp}/6`)")
                        if gh2.button("全ON/OFF", key=f"grp_tog_{row_start}_{col_idx}", use_container_width=True):
                            st.session_state["_pending_nb_action"] = ("toggle_group", grp_name)
                            st.rerun()
                        for nb in grp_nbs:
                            global_idx = ALL_REAL_NOTEBOOKS.index(nb)
                            chk_key = f"nb_chk_{global_idx}"
                            short_lbl = nb.split("_", 1)[1] if "_" in nb else nb
                            if nb in rec_nb_set:
                                short_lbl = f"⭐ {short_lbl}"
                            elif nb in cross_nb_set:
                                short_lbl = f"🔗 {short_lbl}"
                            st.checkbox(
                                short_lbl,
                                key=chk_key,
                                on_change=_on_toggle_nb_checkbox,
                                args=(nb, chk_key),
                            )

        priority_notebooks = list(st.session_state.get("bld_selected_notebooks", []))
        max_nb_per_turn = LIMITS.get("MAX_NOTEBOOKS_PER_TURN", 3)
        if len(priority_notebooks) > max_nb_per_turn:
            nb_phases = plan_notebook_relay_phases(priority_notebooks, max_nb_per_turn)
            phase_preview = " ｜ ".join(
                f"**Phase {i}**: {', '.join(n.split('_')[0] + '_' + n.split('_')[1] if '_' in n else n for n in ch)}"
                for i, ch in enumerate(nb_phases, start=1)
            )
            st.info(
                f"🔁 **分割精読リレー自動適用中**（**{len(priority_notebooks)}冊** ＞ 1ターン上限{max_nb_per_turn}冊 → 全{len(nb_phases) + 1}段階）  \n"
                f"{phase_preview} ｜ **Phase {len(nb_phases) + 1}**: 最終統合＆反証"
            )
        else:
            st.caption(f"現在 **{len(priority_notebooks)}冊** 選択中（3冊以内のため単一ターン精読モード）")

        st.divider()

        # 3層スコープ自動ルーティング＆テーブル選択
        routed = route_three_layer_sources(
            snapshot_df=snapshot_df,
            categories_df=active_cats,
            registry_df=registry_df,
            selected_cat_row=selected_cat_row,
            basket_signals=basket_signals,
            region_meta=region_meta,
            free_text=f"{theme_title} {user_memo} {angle}",
            override_priority_notebooks=priority_notebooks,
        )

        doc_ctx_sig = f"{cat_l1}|{cat_l2}|{basket_sig_ids}|{','.join(sorted(priority_notebooks))}"

        t_l1, t_l2, t_l3, t_stat = st.tabs([
            f"Layer 1: コア根拠 ({len(routed['layer1_core'])}件)",
            f"Layer 2: 広域クロス ({len(routed['layer2_cross'])}件)",
            f"Layer 3: 対照・反証 ({len(routed['layer3_counter'])}件)",
            f"マクロ統計系列 ({len(routed['macro_series'])}件)",
        ])

        with t_l1:
            sel_l1 = _render_doc_table_selector(
                routed["layer1_core"], "layer1", LIMITS["LAYER1_CORE_MAX"], doc_ctx_sig, "_core_score"
            )
        with t_l2:
            sel_l2 = _render_doc_table_selector(
                routed["layer2_cross"], "layer2", min(6, LIMITS["LAYER2_CROSS_MAX"]), doc_ctx_sig, "_cross_score"
            )
        with t_l3:
            sel_l3 = _render_doc_table_selector(
                routed["layer3_counter"], "layer3", LIMITS["LAYER3_COUNTER_MAX"], doc_ctx_sig, "_counter_score"
            )
        with t_stat:
            sel_macro = _render_doc_table_selector(
                routed["macro_series"], "macro", LIMITS["MAX_MACRO_SERIES_RECOMMENDED"], doc_ctx_sig, "_core_score"
            )
            if routed["counterpart_series_ids"]:
                st.caption("🔗 統計ディクショナリ対照確認推奨: " + ", ".join(f"`{c}`" for c in routed["counterpart_series_ids"]))
            if routed["pitfall_notes"]:
                with st.expander("⚠️ 自動結合された解釈注意点・アンカー資料"):
                    for pf in routed["pitfall_notes"]:
                        st.write(f"- {pf}")

        # S-2修正: クラッシュしない独立確定リスト方式の手動追加検索
        if "bld_manual_selected_docs" not in st.session_state:
            st.session_state["bld_manual_selected_docs"] = {}
        manual_store: Dict[str, Dict[str, Any]] = st.session_state["bld_manual_selected_docs"]

        with st.expander(f"➕ 保有DB索引から任意資料を手動追加検索（現在追加済: {len(manual_store)}件）"):
            if manual_store:
                st.markdown("**手動追加済みの資料（Layer 1へ合算）**")
                for msid, mdoc in list(manual_store.items()):
                    mc1, mc2 = st.columns([9, 1])
                    mc1.caption(_format_doc_option_label(mdoc))
                    if mc2.button("✖", key=f"rm_manual_{msid}"):
                        manual_store.pop(msid, None)
                        st.session_state["bld_manual_selected_docs"] = manual_store
                        st.rerun()

            manual_q = st.text_input("資料タイトル・DB名・統計IDで検索", key="bld_manual_search")
            if manual_q.strip() and snapshot_df is not None and not snapshot_df.empty:
                q_low = manual_q.strip().lower()
                hits_df = snapshot_df[
                    snapshot_df["title"].astype(str).str.lower().str.contains(q_low, regex=False, na=False)
                    | snapshot_df["doc_or_series_id"].astype(str).str.lower().str.contains(q_low, regex=False, na=False)
                    | snapshot_df["category_tags"].astype(str).str.lower().str.contains(q_low, regex=False, na=False)
                ].head(15)
                if not hits_df.empty:
                    for _, hrow in hits_df.iterrows():
                        hdoc = hrow.to_dict()
                        hsid = str(hdoc.get("snapshot_id", ""))
                        hc1, hc2 = st.columns([8.5, 1.5])
                        hc1.caption(_format_doc_option_label(hdoc))
                        already = hsid in manual_store
                        if hc2.button(
                            "✅ 追加済" if already else "➕ 追加",
                            key=f"add_manual_{hsid}",
                            disabled=already,
                            use_container_width=True,
                        ):
                            manual_store[hsid] = hdoc
                            st.session_state["bld_manual_selected_docs"] = manual_store
                            st.rerun()
                else:
                    st.caption("一致する資料が見つかりませんでした。")

    manual_added = list(manual_store.values())
    final_l1 = sel_l1 + [d for d in manual_added if d["snapshot_id"] not in {x["snapshot_id"] for x in sel_l1}]

    # ------------------------------------------------------------------
    # Step D：設定サマリー確認 ＆ 種別B（6層メタ指令書）生成・出力・履歴保存
    # ------------------------------------------------------------------
    st.markdown("#### Step D. 選択サマリー確認 ＆ AI向けメタ指令書の生成・保存")
    s1, s2, s3, s4 = st.columns(4)
    s1.metric("カテゴリー", f"{cat_l2[:12]}…" if len(cat_l2) > 12 else (cat_l2 or "未選択"))
    s2.metric("対象地域", region_path_str.split("/")[-1] if region_path_str != "全国" else "全国")
    s3.metric("参照Notebook", f"{len(priority_notebooks)}冊")
    s4.metric("組込資料＋統計", f"{len(final_l1) + len(sel_l2) + len(sel_l3)}資料 / {len(sel_macro)}統計")

    if st.button("🚀 メタ指令書（種別B・6層構造）を生成する（API消費ゼロ）", type="primary", use_container_width=True):
        result_b = build_six_layer_meta_instruction(
            persona=cfg["persona"],
            depth_level=cfg["depth_level"],
            target_tool=cfg["target_tool"],
            meta_mode=cfg["meta_mode"],
            verbosity=cfg["verbosity"],
            category_l1=cat_l1,
            category_l2=cat_l2,
            angle=angle,
            theme_title=theme_title.strip() or f"{cat_l2}（{angle}）",
            user_memo=user_memo,
            basket_signals=basket_signals,
            region_meta=region_meta,
            include_region_details=include_region_details,
            priority_notebooks=priority_notebooks,
            layer1_docs=final_l1,
            layer2_docs=sel_l2,
            layer3_docs=sel_l3,
            macro_series=sel_macro,
            counterpart_series_ids=routed["counterpart_series_ids"],
            pitfall_notes=routed["pitfall_notes"],
            selected_guardrail_ids=cfg["selected_guardrails"],
            templates_df=templates_df,
            diff_context=diff_context,
        )
        result_b["meta_snapshot"] = {
            "category_l1": cat_l1,
            "category_l2": cat_l2,
            "region_path": region_path_str,
            "theme_title": theme_title.strip() or f"{cat_l2}（{angle}）",
            "basket_topic_ids": [str(s.get("topic_id", "")) for s in basket_signals if str(s.get("topic_id", ""))],
            "layer1_ids": [str(d["snapshot_id"]) for d in final_l1],
            "layer2_ids": [str(d["snapshot_id"]) for d in sel_l2],
            "layer3_ids": [str(d["snapshot_id"]) for d in sel_l3],
            "macro_ids": [str(m.get("doc_or_series_id", "")) for m in sel_macro],
            "priority_notebooks": priority_notebooks,
        }
        st.session_state["last_builder_result"] = result_b

    res_b = st.session_state.get("last_builder_result")
    if res_b:
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("文字数", f"{res_b['char_count']:,} 文字")
        k2.metric("概算トークン", f"約 {res_b['est_tokens']:,} tokens")
        k3.metric(
            "参照Notebook",
            f"{res_b.get('notebook_count', 0)}冊"
            + ("（分割リレー）" if res_b.get("notebook_relay_active") else ""),
        )
        k4.metric("Tier3 事前投入URL", f"{len(res_b['preload_urls'])} 本")

        if res_b.get("recommend_relay"):
            st.warning(
                "📏 指令書が 6,000 文字を超えています。サイドバーで『標準凝縮』へ切り替えるか、"
                "想定実行環境を『分割精読 → 統合合成リレー』へ設定すると、Gemini の回答精度が安定します。"
            )

        st.code(res_b["prompt"], language="markdown")

        st.download_button(
            "📥 メタ指令書全文を .md ファイルでダウンロード",
            data=res_b["prompt"].encode("utf-8"),
            file_name=f"meta_instruction_{today_jst_str()}.md",
            mime="text/markdown",
            use_container_width=True,
        )

        if res_b["preload_urls"]:
            with st.expander(f"📎 NotebookLM用・事前ソース投入URLリスト（Tier 3未同期 {len(res_b['preload_urls'])}本）"):
                st.caption("NotebookLMへ手動で「ウェブサイト」ソース追加する際にそのままコピーしてください。")
                st.code("\n".join(res_b["preload_urls"]), language="text")

        with st.container(border=True):
            st.markdown("##### 💾 生成履歴の保存 ＆ 翌朝GASパーソナル監視トリガー登録")
            s_c1, s_c2 = st.columns(2)
            default_next_rev = (now_jst() + timedelta(days=30)).date()
            next_rev_date = s_c1.date_input("定点観測の次回見直し予定日", value=default_next_rev, key="bld_next_rev")
            mark_used = s_c2.checkbox(
                "バスケット元シグナルを自動で USED に更新する",
                value=True,
                key="bld_mark_used",
            )
            w_c1, w_c2 = st.columns(2)
            watch_series = w_c1.text_input(
                "翌朝GAS監視する統計 Series_ID（カンマ区切り・一致時+15点）",
                key="bld_watch_series",
                placeholder="例: JP_JGB_10Y,JP_TK_DI_ALL_S,US_HIGH_YIELD_OAS",
            )
            watch_keywords = w_c2.text_input(
                "翌朝GAS監視するキーワード（カンマ区切り・一致時+15点）",
                key="bld_watch_keywords",
                placeholder="例: 米国関税,静岡県西部,価格転嫁",
            )
            save_memo = st.text_input("保存メモ（任意）", key="bld_save_memo")

            if st.button("💾 05_Generation_History へ保存＆監視登録", type="primary", use_container_width=True):
                meta_snap = res_b.get("meta_snapshot", {})
                hid = build_history_id()
                parent_hid = str(diff_context.get("parent_history_id", "")) if diff_context else ""
                ok, msg, _ = append_generation_history({
                    "history_id": hid,
                    "created_at": now_jst().strftime("%Y-%m-%d %H:%M:%S"),
                    "base_date": today_jst_str(),
                    "source_topic_id": ",".join(meta_snap.get("basket_topic_ids", [])),
                    "parent_history_id": parent_hid,
                    "persona": cfg["persona"],
                    "target_tool": cfg["target_tool"],
                    "depth_level": cfg["depth_level"],
                    "category_l1": meta_snap.get("category_l1", cat_l1),
                    "category_l2": meta_snap.get("category_l2", cat_l2),
                    "region_path": meta_snap.get("region_path", region_path_str),
                    "theme_title": meta_snap.get("theme_title", theme_title),
                    "selected_sources_json": meta_snap,
                    "generated_prompt": res_b["prompt"],
                    "notebook_preload_urls": "\n".join(res_b["preload_urls"]),
                    "report_doc_url": "",
                    "next_review_date": next_rev_date.strftime("%Y-%m-%d") if next_rev_date else "",
                    "memo": save_memo,
                    "output_kind": res_b["output_kind"],
                    "watch_series_ids": watch_series.strip(),
                    "watch_keywords": watch_keywords.strip(),
                })
                if ok:
                    st.success(msg)
                    if mark_used and meta_snap.get("basket_topic_ids"):
                        cnt, u_msg = batch_mark_topics_used(meta_snap["basket_topic_ids"])
                        if cnt > 0:
                            st.info(u_msg)
                else:
                    st.error(msg)
