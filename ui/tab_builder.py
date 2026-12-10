"""タブ2：調査対象絞り込み＆3層スコープ・6層メタ指令書ビルダー（状態安全同期・API消費ゼロ）."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st

from config import (
    ACCESS_TIER_META,
    LIMITS,
    now_jst,
    parse_csv_tokens,
    to_bool,
    today_jst_str,
)
from services.db_router import collect_notebook_candidates, parse_region_scope_to_3tier, route_three_layer_sources
from services.meta_prompt_engine import build_six_layer_meta_instruction, plan_notebook_relay_phases
from services.sheets_client import (
    append_generation_history,
    batch_mark_topics_used,
    build_history_id,
)


def _apply_pending_builder_payload_before_widgets(
    categories_df: pd.DataFrame,
    regions_df: pd.DataFrame,
) -> None:
    """【v1.0.1安全状態同期継承】全ウィジェット描画前にバスケット引継データを session_state へ反映する."""
    payload = st.session_state.pop("pending_builder_payload", None)
    if not payload:
        return

    signals: List[Dict[str, Any]] = payload.get("signals", [])
    st.session_state["builder_basket_signals"] = signals
    st.session_state["builder_diff_context"] = payload.get("diff_context")

    if not signals:
        return

    lead = signals[0]
    cat_l1 = str(lead.get("category_l1", "")).strip()
    cat_l2 = str(lead.get("category_l2", "")).strip()

    if categories_df is not None and not categories_df.empty:
        valid_l1 = categories_df["category_l1"].astype(str).unique().tolist()
        if cat_l1 in valid_l1:
            st.session_state["bld_cat_l1"] = cat_l1
            valid_l2 = categories_df[categories_df["category_l1"].astype(str) == cat_l1]["category_l2"].astype(str).tolist()
            if cat_l2 in valid_l2:
                st.session_state["bld_cat_l2"] = cat_l2

    # 複数バスケット時は掛け合わせ件名・単一時はそのまま反映
    if len(signals) == 1:
        st.session_state["bld_theme_title"] = str(lead.get("title", "")).strip()
    else:
        cats_joined = " × ".join(dict.fromkeys(str(s.get("category_l2", "")).strip() for s in signals if str(s.get("category_l2", "")).strip()))
        st.session_state["bld_theme_title"] = f"{cats_joined} 複合検証（選択シグナル{len(signals)}件統合）"

    # 地域3階層自動復元
    reg_scope = str(lead.get("region_scope", "")).strip()
    l1_area, l2_pref, l3_dist = parse_region_scope_to_3tier(reg_scope, regions_df)
    st.session_state["bld_reg_l1"] = l1_area
    st.session_state["bld_reg_l2"] = l2_pref
    st.session_state["bld_reg_l3"] = l3_dist
    if l2_pref not in ("全国", ""):
        st.session_state["bld_use_region"] = True

    # 監視トリガー初期値も自動セット
    macro_codes: List[str] = []
    for s in signals:
        for mc in parse_csv_tokens(s.get("matched_macro_codes")):
            if mc not in macro_codes:
                macro_codes.append(mc)
    st.session_state["bld_watch_series"] = ",".join(macro_codes[:8])
    st.session_state["bld_watch_keywords"] = ",".join(
        dict.fromkeys(str(s.get("category_l2", "")).strip() for s in signals if str(s.get("category_l2", "")).strip())
    )


def _format_doc_option_label(doc: Dict[str, Any]) -> str:
    tier = str(doc.get("access_tier", "NOTEBOOK_READY"))
    meta = ACCESS_TIER_META.get(tier, {"emoji": "⚪", "badge": f"[{tier}]"})
    pub = str(doc.get("published_date", "") or "-")
    title = str(doc.get("title", ""))[:65]
    return f"{meta['emoji']}{meta['badge']} [{doc.get('db_id', '')}] {title} ({pub})"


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
        st.info(
            f"🔄 **定点観測・差分モード稼働中**：前回調査 `{diff_context.get('parent_history_id', '')}`"
            f"（基準日: {diff_context.get('since_date', '')}）からの変化点抽出が有効です。"
        )
        if st.button("定点観測モードを解除", key="clear_diff_mode"):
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
    # Step A：テーマ・カテゴリー・切り口
    # ------------------------------------------------------------------
    st.markdown("#### Step A. テーマ・カテゴリー・仮説設定")
    selected_cat_row: Optional[Dict[str, Any]] = None
    cat_l1 = ""
    cat_l2 = ""
    angle = ""

    if not active_cats.empty:
        l1_list = list(dict.fromkeys(active_cats["category_l1"].astype(str).tolist()))
        if st.session_state.get("bld_cat_l1") not in l1_list:
            st.session_state["bld_cat_l1"] = l1_list[0]
        c_a1, c_a2 = st.columns(2)
        cat_l1 = c_a1.selectbox("大分類", options=l1_list, key="bld_cat_l1")

        sub_l2_df = active_cats[active_cats["category_l1"].astype(str) == cat_l1]
        l2_list = sub_l2_df["category_l2"].astype(str).tolist()
        if st.session_state.get("bld_cat_l2") not in l2_list:
            st.session_state["bld_cat_l2"] = l2_list[0]
        cat_l2 = c_a2.selectbox("中分類", options=l2_list, key="bld_cat_l2")

        cat_match = sub_l2_df[sub_l2_df["category_l2"].astype(str) == cat_l2]
        if not cat_match.empty:
            selected_cat_row = cat_match.iloc[0].to_dict()
            angle_opts = [a.strip() for a in str(selected_cat_row.get("angle_options", "")).split("|") if a.strip()]
            angle_opts.append("自由記述 / 総合分析")
            if st.session_state.get("bld_angle") not in angle_opts:
                st.session_state["bld_angle"] = angle_opts[0]
            angle = st.selectbox("主な切り口", options=angle_opts, key="bld_angle")
    else:
        st.warning("03_Category_Master が空です。先に GAS のセットアップを実行してください。")

    theme_title = st.text_input(
        "調査テーマ件名（空欄時はカテゴリー×切り口から自動設定）",
        key="bld_theme_title",
        placeholder="例：日銀追加利上げと米国関税が静岡県西部・自動車部品中小企業の資金繰りに与える影響",
    )
    user_memo = st.text_area(
        "検証したい仮説・背景・面談/投資メモ（任意・固有名詞は一般化）",
        key="bld_user_memo",
        height=85,
        placeholder="例：金利上昇と為替変動が同時進行する中、売上10億円規模Tier2企業の粗利・借入返済耐性を点検したい",
    )

    # ------------------------------------------------------------------
    # Step B：地域3階層フィルター（全国 / 8地方 / 47都道府県 / 県内地区）
    # ------------------------------------------------------------------
    st.markdown("#### Step B. 地域3階層コンテキスト設定（任意）")
    region_rec = bool(selected_cat_row and to_bool(selected_cat_row.get("region_filter_recommended", False)))
    if "bld_use_region" not in st.session_state:
        st.session_state["bld_use_region"] = region_rec

    use_region = st.checkbox(
        "地域3階層フィルターを適用する" + ("（⭐ このカテゴリーでは併用推奨）" if region_rec else ""),
        key="bld_use_region",
    )

    region_meta: Optional[Dict[str, Any]] = None
    include_region_details = True
    region_path_str = "全国"

    if use_region and not active_regs.empty:
        r_c1, r_c2, r_c3 = st.columns(3)
        l1_areas = list(dict.fromkeys(active_regs["region_l1_area"].astype(str).tolist()))
        if st.session_state.get("bld_reg_l1") not in l1_areas:
            st.session_state["bld_reg_l1"] = "中部" if "中部" in l1_areas else l1_areas[0]
        reg_l1 = r_c1.selectbox("地方区分", options=l1_areas, key="bld_reg_l1")

        sub_pref = active_regs[active_regs["region_l1_area"].astype(str) == reg_l1]
        l2_prefs = list(dict.fromkeys(sub_pref["region_l2_pref"].astype(str).tolist()))
        if st.session_state.get("bld_reg_l2") not in l2_prefs:
            st.session_state["bld_reg_l2"] = "静岡県" if "静岡県" in l2_prefs else l2_prefs[0]
        reg_l2 = r_c2.selectbox("都道府県", options=l2_prefs, key="bld_reg_l2")

        sub_dist = sub_pref[sub_pref["region_l2_pref"].astype(str) == reg_l2]
        l3_dists = list(dict.fromkeys(sub_dist["region_l3_district"].astype(str).tolist()))
        if st.session_state.get("bld_reg_l3") not in l3_dists:
            default_d = next((d for d in l3_dists if "西部" in d), l3_dists[0])
            st.session_state["bld_reg_l3"] = default_d
        reg_l3 = r_c3.selectbox("県内地区区分", options=l3_dists, key="bld_reg_l3")

        rm_df = sub_dist[sub_dist["region_l3_district"].astype(str) == reg_l3]
        if not rm_df.empty:
            region_meta = rm_df.iloc[0].to_dict()
            region_path_str = f"{reg_l1}/{reg_l2}/{reg_l3}"
            st.session_state["active_region_meta"] = region_meta
            include_region_details = st.checkbox(
                f"主要自治体・主要産業・地域統計キーワードを自動注入（{region_meta.get('key_industries', '')[:55]}…）",
                value=True,
                key="bld_inc_reg_detail",
            )
    else:
        st.session_state["active_region_meta"] = None

    # ------------------------------------------------------------------
    # Step C：保有DB 3層スコープ自動ルーティング＆参照Notebook自由選択（全24冊・上限なし）
    # ------------------------------------------------------------------
    st.markdown("#### Step C. 参照NotebookLM（全24冊自由選択）＆ 保有DB 3層スコープ")

    nb_bundle = collect_notebook_candidates(
        selected_cat_row=selected_cat_row,
        basket_signals=basket_signals,
        categories_df=active_cats,
        snapshot_df=snapshot_df,
    )
    all_nb_options = nb_bundle["all_notebooks"]
    rec_nbs = [n for n in nb_bundle["recommended_notebooks"] if n in all_nb_options]
    cross_nbs = [n for n in nb_bundle["cross_notebooks"] if n in all_nb_options]

    # カテゴリーまたはバスケット構成が変わった際のみ推奨セットへ自動同期（手動調整は維持）
    basket_sig_ids = ",".join(str(s.get("topic_id", "")) for s in basket_signals)
    nb_ctx_sig = f"{cat_l1}|{cat_l2}|{basket_sig_ids}"

    # ウィジェット描画前の遅延アクション反映（隣接NB追加／推奨リセット）
    pending_nb_action = st.session_state.pop("_pending_nb_action", None)
    if pending_nb_action == "reset_rec":
        st.session_state["bld_selected_notebooks"] = list(rec_nbs)
        st.session_state["_last_nb_ctx_sig"] = nb_ctx_sig
    elif pending_nb_action == "add_cross":
        cur_list = list(st.session_state.get("bld_selected_notebooks", rec_nbs))
        for cn in cross_nbs:
            if cn not in cur_list:
                cur_list.append(cn)
        st.session_state["bld_selected_notebooks"] = cur_list
        st.session_state["_last_nb_ctx_sig"] = nb_ctx_sig
    elif st.session_state.get("_last_nb_ctx_sig") != nb_ctx_sig or "bld_selected_notebooks" not in st.session_state:
        st.session_state["bld_selected_notebooks"] = list(rec_nbs)
        st.session_state["_last_nb_ctx_sig"] = nb_ctx_sig
    else:
        st.session_state["bld_selected_notebooks"] = [
            n for n in st.session_state.get("bld_selected_notebooks", []) if n in all_nb_options
        ]

    priority_notebooks = st.multiselect(
        "📚 参照する NotebookLM（上限なし・保有24冊から自由に追加/解除可／4冊以上で分割精読リレー自動適用）",
        options=all_nb_options,
        key="bld_selected_notebooks",
    )

    nb_btn_c1, nb_btn_c2 = st.columns([1.4, 1.0])
    with nb_btn_c1:
        if cross_nbs:
            if st.button(
                f"➕ 隣接カテゴリー推奨NBも追加（+{len(cross_nbs)}冊）",
                key="btn_add_cross_nbs",
                use_container_width=True,
            ):
                st.session_state["_pending_nb_action"] = "add_cross"
                st.rerun()
        else:
            st.caption("全24冊（日銀6・公庫6・海外6・国際経済6）から任意に選択できます。")
    with nb_btn_c2:
        if st.button("🔄 推奨セットへ戻す", key="btn_reset_rec_nbs", use_container_width=True):
            st.session_state["_pending_nb_action"] = "reset_rec"
            st.rerun()

    max_nb_per_turn = LIMITS.get("MAX_NOTEBOOKS_PER_TURN", 3)
    if len(priority_notebooks) > max_nb_per_turn:
        nb_phases = plan_notebook_relay_phases(priority_notebooks, max_nb_per_turn)
        st.info(
            f"🔁 **分割精読リレー自動適用中**：参照Notebookが **{len(priority_notebooks)}冊**（1ターン推奨上限 {max_nb_per_turn}冊超過）のため、"
            f"メタ指令書へ **全{len(nb_phases) + 1}段階（1ターン最大{max_nb_per_turn}冊×{len(nb_phases)}フェーズ＋最終統合）** の連続リレー指示を自動挿入します。"
        )
    else:
        st.caption(f"現在 **{len(priority_notebooks)}冊** 選択中（3冊以内のため単一ターン精読モード）")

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

    t_l1, t_l2, t_l3, t_stat = st.tabs([
        f"Layer 1: コア根拠 ({len(routed['layer1_core'])}件)",
        f"Layer 2: 広域クロス ({len(routed['layer2_cross'])}件)",
        f"Layer 3: 対照・反証 ({len(routed['layer3_counter'])}件)",
        f"マクロ統計系列 ({len(routed['macro_series'])}件)",
    ])

    def _select_docs_from_pool(pool: List[Dict[str, Any]], key_prefix: str, default_take: int) -> List[Dict[str, Any]]:
        if not pool:
            st.caption("自動一致する候補がありません。")
            return []
        id_map = {str(d["snapshot_id"]): d for d in pool}
        opts = list(id_map.keys())
        def_vals = opts[:default_take]
        # 候補変化による StreamlitAPIException を完全回避する安全同期
        state_key = f"ms_{key_prefix}"
        if state_key in st.session_state:
            st.session_state[state_key] = [x for x in st.session_state[state_key] if x in id_map]
            if not st.session_state[state_key]:
                st.session_state[state_key] = def_vals
        chosen_ids = st.multiselect(
            "指令書へ組み込む資料（複数選択・解除可）",
            options=opts,
            default=def_vals if state_key not in st.session_state else None,
            format_func=lambda sid: _format_doc_option_label(id_map[sid]),
            key=state_key,
        )
        return [id_map[sid] for sid in chosen_ids if sid in id_map]

    with t_l1:
        sel_l1 = _select_docs_from_pool(routed["layer1_core"], "layer1", LIMITS["LAYER1_CORE_MAX"])
    with t_l2:
        sel_l2 = _select_docs_from_pool(routed["layer2_cross"], "layer2", min(6, LIMITS["LAYER2_CROSS_MAX"]))
    with t_l3:
        sel_l3 = _select_docs_from_pool(routed["layer3_counter"], "layer3", LIMITS["LAYER3_COUNTER_MAX"])
    with t_stat:
        sel_macro = _select_docs_from_pool(routed["macro_series"], "macro", LIMITS["MAX_MACRO_SERIES_RECOMMENDED"])
        if routed["counterpart_series_ids"]:
            st.caption("🔗 統計ディクショナリ対照確認推奨: " + ", ".join(f"`{c}`" for c in routed["counterpart_series_ids"]))
        if routed["pitfall_notes"]:
            with st.expander("⚠️ 自動結合された解釈注意点・アンカー資料"):
                for pf in routed["pitfall_notes"]:
                    st.write(f"- {pf}")

    # 手動追加検索（全スナップショット横断）
    with st.expander("➕ 保有DB索引から任意資料を手動追加検索（Layer 1へ追加）"):
        manual_q = st.text_input("資料タイトル・DB名・統計IDで検索", key="bld_manual_search")
        manual_added: List[Dict[str, Any]] = []
        if manual_q.strip() and snapshot_df is not None and not snapshot_df.empty:
            q_low = manual_q.strip().lower()
            hits_df = snapshot_df[
                snapshot_df["title"].astype(str).str.lower().str.contains(q_low, regex=False, na=False)
                | snapshot_df["doc_or_series_id"].astype(str).str.lower().str.contains(q_low, regex=False, na=False)
                | snapshot_df["category_tags"].astype(str).str.lower().str.contains(q_low, regex=False, na=False)
            ].head(20)
            if not hits_df.empty:
                m_map = {str(r["snapshot_id"]): r.to_dict() for _, r in hits_df.iterrows()}
                m_opts = list(m_map.keys())
                m_ids = st.multiselect(
                    "追加する資料を選択",
                    options=m_opts,
                    format_func=lambda sid: _format_doc_option_label(m_map[sid]),
                    key="bld_manual_picks",
                )
                manual_added = [m_map[sid] for sid in m_ids if sid in m_map]
            else:
                st.caption("一致する資料が見つかりませんでした。")

    final_l1 = sel_l1 + [d for d in manual_added if d["snapshot_id"] not in {x["snapshot_id"] for x in sel_l1}]

    # ------------------------------------------------------------------
    # Step D：種別B（6層メタ指令書）生成・出力・履歴＆監視トリガー保存
    # ------------------------------------------------------------------
    st.divider()
    st.markdown("#### Step D. AI向けメタ指令書（調査プロンプト生成指示）の生成＆出力")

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

        # NotebookLM用・Tier 3 未同期URL別枠表示（v1.0.1機能継承）
        if res_b["preload_urls"]:
            with st.expander(f"📎 NotebookLM用・事前ソース投入URLリスト（Tier 3未同期 {len(res_b['preload_urls'])}本）"):
                st.caption("NotebookLMへ手動で「ウェブサイト」ソース追加する際にそのままコピーしてください。")
                st.code("\n".join(res_b["preload_urls"]), language="text")

        # 履歴保存＆翌朝監視トリガー登録フォーム（ノンブロッキング保証）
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
