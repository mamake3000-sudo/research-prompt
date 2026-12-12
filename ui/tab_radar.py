"""タブ1：広域シグナル・レーダー＆意思決定支援（テーマ未決定モード種別A＋直感ピル絞り込み＋即時バスケット選択）."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from config import (
    ALERT_DIRECTION_LABELS,
    ORIGIN_TYPE_LABELS,
    now_jst,
    safe_int,
    to_bool,
    today_jst_str,
)
from services.db_router import compute_persona_display_score, extract_region_tokens
from services.meta_prompt_engine import (
    build_topic_selector_instruction,
    extract_clean_urls,
    is_google_news_redirect,
)
from services.sheets_client import (
    append_generation_history,
    build_history_id,
    update_topic_status,
)
from ui.widgets import score_tier_badge, single_pill_selector

QUICK_FILTER_OPTIONS = [
    ("ALL", "📋 すべて"),
    ("HIGH", "🔥 重要65点+"),
    ("GAP", "⚡ 逆張りギャップ"),
    ("WATCH", "🔔 個人監視一致"),
    ("STAT_EVT", "📊 統計・先回り"),
    ("MARKET", "📈 株式6手法"),
    ("DB_NEW", "📚 保有DB新着"),
]


def _format_breakdown(raw_json: Any) -> str:
    try:
        d = json.loads(str(raw_json or "{}"))
        if not isinstance(d, dict) or not d:
            return "内訳なし"
        parts = [
            f"異常度:{d.get('anomaly', 0)}/35",
            f"話題度:{d.get('buzz', 0)}/25",
            f"DB密度:{d.get('db_density', 0)}/25",
            f"緊急性:{d.get('urgency', 0)}/15",
        ]
        if d.get("watch_bonus", 0):
            parts.append(f"個人監視:+{d['watch_bonus']}")
        if d.get("gap_bonus", 0):
            parts.append(f"逆張り:+{d['gap_bonus']}")
        return " ｜ ".join(parts)
    except Exception:
        return "内訳なし"


def _on_toggle_basket(tid: str) -> None:
    """S-3修正: チェックボックス変更時のコールバックで同フレーム内にバスケット状態を即時同期する."""
    chk_val = bool(st.session_state.get(f"basket_chk_{tid}", False))
    cur: List[str] = list(st.session_state.get("radar_basket_ids", []))
    if chk_val and tid not in cur:
        cur.append(tid)
    elif not chk_val and tid in cur:
        cur.remove(tid)
    st.session_state["radar_basket_ids"] = cur


def _clear_basket() -> None:
    """バスケットと個別チェックボックス状態を一括クリアする."""
    for tid in list(st.session_state.get("radar_basket_ids", [])):
        if f"basket_chk_{tid}" in st.session_state:
            st.session_state[f"basket_chk_{tid}"] = False
    st.session_state["radar_basket_ids"] = []


def render_tab_radar(hub_data: Dict[str, pd.DataFrame], cfg: Dict[str, Any]) -> None:
    """タブ1全体を描画する."""
    topics_df = hub_data.get("topics", pd.DataFrame())
    templates_df = hub_data.get("templates", pd.DataFrame())
    categories_df = hub_data.get("categories", pd.DataFrame())
    persona = cfg["persona"]

    st.subheader("📡 広域シグナル・レーダー＆意思決定支援")

    if topics_df is None or topics_df.empty:
        st.info(
            "01_Hot_Topics にシグナルがまだ登録されていません。GASの `runDailyHotTopicCuration`（毎日07:15）を実行するか、"
            "下の『種別A：本日の調査テーマ選定指令書』からWeb直近48時間トレンド探索を開始できます。"
        )
        all_rows: List[Dict[str, Any]] = []
    else:
        all_rows = topics_df.to_dict(orient="records")

    # A-4修正: アクティブ地域トークンを視点別スコア算出へ正しく接続
    active_region_tokens = extract_region_tokens(st.session_state.get("active_region_meta"))
    for r in all_rows:
        r["_display_score"] = compute_persona_display_score(r, persona, active_region_tokens)
    all_rows.sort(
        key=lambda x: (x["_display_score"], str(x.get("detected_date", ""))),
        reverse=True,
    )

    new_rows = [r for r in all_rows if str(r.get("status", "NEW")).upper() == "NEW"]
    top_star_rows = [r for r in new_rows if safe_int(r.get("priority_score"), 0) >= 4 or r["_display_score"] >= 65]

    # ------------------------------------------------------------------
    # 上部：テーマ未決定モード（種別A『本日の調査テーマ選定指令書』ワンクリック出力）
    # ------------------------------------------------------------------
    with st.container(border=True):
        st.markdown("#### 🎯 テーマ未決定モード（何から調べるかAIと決める）")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("未処理シグナル総数", f"{len(new_rows)}件")
        m2.metric("重要度★4〜5（65点以上）", f"{len(top_star_rows)}件")
        stat_cnt = sum(
            1 for r in new_rows
            if str(r.get("origin_type", "")) in ("STAT_ALERT", "UPCOMING_EVENT", "MARKET_SIGNAL_ALERT")
        )
        gap_cnt = sum(1 for r in new_rows if to_bool(r.get("is_gap_alert", False)))
        m3.metric("統計異常・先回り・株式", f"{stat_cnt}件")
        m4.metric("⚡ 逆張りギャップ", f"{gap_cnt}件")

        auto_trigger = bool(st.session_state.pop("_auto_trigger_topic_selector", False))
        gen_selector = st.button(
            "🤖 AIに今日の調査テーマを5案提案させる（種別A 指令書生成・API消費ゼロ）",
            type="primary",
            use_container_width=True,
        )

        if gen_selector or auto_trigger:
            source_pool = new_rows if new_rows else all_rows
            res_a = build_topic_selector_instruction(
                top_signals=source_pool,
                persona=persona,
                region_meta=st.session_state.get("active_region_meta"),
                templates_df=templates_df,
            )
            st.session_state["last_topic_selector_result"] = res_a

        if st.session_state.get("last_topic_selector_result"):
            res_a = st.session_state["last_topic_selector_result"]
            st.success(
                f"種別A『本日の調査テーマ選定指令書』を生成しました（{res_a['char_count']:,}文字 / 概算約{res_a['est_tokens']:,}トークン）。"
                "下のコードブロック右上のコピーボタンで Gemini チャットへそのまま貼り付けてください。"
            )
            st.code(res_a["prompt"], language="markdown")
            dl_c1, dl_c2 = st.columns(2)
            with dl_c1:
                st.download_button(
                    "📥 指令書（種別A）を .md ダウンロード",
                    data=res_a["prompt"].encode("utf-8"),
                    file_name=f"topic_selector_{today_jst_str()}.md",
                    mime="text/markdown",
                    use_container_width=True,
                )
            with dl_c2:
                if st.button("💾 この種別A指令書を履歴へ保存", use_container_width=True):
                    hid = build_history_id()
                    ok, msg, _ = append_generation_history({
                        "history_id": hid,
                        "created_at": now_jst().strftime("%Y-%m-%d %H:%M:%S"),
                        "base_date": today_jst_str(),
                        "source_topic_id": ",".join(str(r.get("topic_id", "")) for r in new_rows[:10]),
                        "parent_history_id": "",
                        "persona": persona,
                        "target_tool": "TOPIC_SELECTOR",
                        "depth_level": cfg["depth_level"],
                        "category_l1": "全カテゴリー横断",
                        "category_l2": "本日の調査テーマ選定",
                        "region_path": "全国",
                        "theme_title": f"本日の調査テーマ選定（{today_jst_str()}）",
                        "selected_sources_json": {"signal_count": len(new_rows[:12])},
                        "generated_prompt": res_a["prompt"],
                        "notebook_preload_urls": "",
                        "report_doc_url": "",
                        "next_review_date": "",
                        "memo": "種別A（テーマ未決定モード）から生成",
                        "output_kind": "TOPIC_SELECTOR",
                        "watch_series_ids": "",
                        "watch_keywords": "",
                    })
                    if ok:
                        st.success(msg)
                    else:
                        st.error(msg)

    st.divider()

    # ------------------------------------------------------------------
    # 中部：直感クイック絞り込みピル ＆ 大分類ドリルダウン
    # ------------------------------------------------------------------
    st.markdown("#### 🔎 4系統シグナル一覧 ＆ 複数バスケット選択")

    qf_keys = [k for k, _ in QUICK_FILTER_OPTIONS]
    qf_labels = dict(QUICK_FILTER_OPTIONS)
    quick_filter = single_pill_selector(
        "クイック絞り込み",
        options=qf_keys,
        key="radar_quick_filter",
        format_func=lambda k: qf_labels[k],
    )

    # 大分類カテゴリーピル
    l1_choices = ["すべて"]
    if categories_df is not None and not categories_df.empty and "category_l1" in categories_df.columns:
        l1_choices += list(dict.fromkeys(categories_df["category_l1"].astype(str).tolist()))
    else:
        l1_choices += list(dict.fromkeys(str(r.get("category_l1", "")).strip() for r in all_rows if str(r.get("category_l1", "")).strip()))

    sel_cat_l1 = single_pill_selector(
        "大分類カテゴリー絞り込み",
        options=l1_choices,
        key="radar_cat_l1_filter",
    )

    kw_col, adv_col = st.columns([3, 1.2])
    kw_query = kw_col.text_input(
        "キーワード検索（見出し・要約・統計ID・カテゴリー）",
        placeholder="例: 日銀, 関税, 自動車, JP_CPI_CORE",
        key="radar_kw_query",
    )
    lookback_days = adv_col.selectbox(
        "検知期間",
        options=[3, 7, 14, 30, 90],
        index=2,
        format_func=lambda d: f"直近{d}日以内",
        key="radar_lookback_days",
    )

    with st.expander("🎛️ 詳細フィルタ（系統・ステータス・最低スコア）", expanded=False):
        f1, f2, f3 = st.columns([2.2, 1.4, 1.4])
        all_origins = list(ORIGIN_TYPE_LABELS.keys())
        # A-4修正: 手動登録・オンデマンド系も含め全系統を初期選択
        sel_origins = f1.multiselect(
            "系統フィルタ",
            options=all_origins,
            default=all_origins,
            format_func=lambda k: ORIGIN_TYPE_LABELS.get(k, k),
            key="radar_sel_origins",
        )
        sel_statuses = f2.multiselect(
            "ステータス",
            options=["NEW", "HOLD", "USED", "ARCHIVED"],
            default=["NEW", "HOLD"],
            key="radar_sel_statuses",
        )
        min_score = f3.slider("最低スコア", min_value=0, max_value=100, value=0, step=5, key="radar_min_score")

    cutoff_str = (now_jst() - timedelta(days=int(lookback_days))).strftime("%Y-%m-%d")
    filtered: List[Dict[str, Any]] = []
    for r in all_rows:
        st_val = str(r.get("status", "NEW")).upper()
        if sel_statuses and st_val not in sel_statuses:
            continue
        orig = str(r.get("origin_type", "")).upper()
        if sel_origins and orig not in sel_origins:
            continue
        if sel_cat_l1 != "すべて" and str(r.get("category_l1", "")).strip() != sel_cat_l1:
            continue
        # クイック絞り込み判定
        if quick_filter == "HIGH" and r["_display_score"] < 65:
            continue
        elif quick_filter == "GAP" and not to_bool(r.get("is_gap_alert", False)):
            continue
        elif quick_filter == "WATCH" and not str(r.get("matched_watch_history_id", "")).strip():
            continue
        elif quick_filter == "STAT_EVT" and orig not in ("STAT_ALERT", "UPCOMING_EVENT"):
            continue
        elif quick_filter == "MARKET" and orig != "MARKET_SIGNAL_ALERT":
            continue
        elif quick_filter == "DB_NEW" and orig != "DB_NEW_ARRIVAL":
            continue

        if r["_display_score"] < min_score:
            continue
        det_d = str(r.get("detected_date", "")).strip()[:10]
        if det_d and det_d < cutoff_str:
            continue
        if kw_query.strip():
            hay = " ".join(
                str(r.get(k, "") or "")
                for k in ("title", "summary", "why_now", "category_l1", "category_l2", "matched_macro_codes", "region_scope")
            ).lower()
            if kw_query.strip().lower() not in hay:
                continue
        filtered.append(r)

    # ------------------------------------------------------------------
    # 常設バスケット・サマリーバー（S-3修正によりチェック即時反映）
    # ------------------------------------------------------------------
    if "radar_basket_ids" not in st.session_state:
        st.session_state["radar_basket_ids"] = []
    id_map = {str(r.get("topic_id", "")): r for r in all_rows}
    basket_ids: List[str] = [tid for tid in st.session_state["radar_basket_ids"] if tid in id_map]
    st.session_state["radar_basket_ids"] = basket_ids

    with st.container(border=True):
        b_col1, b_col2, b_col3 = st.columns([3.2, 1.4, 1.0])
        with b_col1:
            if basket_ids:
                chips = " / ".join(f"`{str(id_map[tid].get('title', ''))[:24]}…`" for tid in basket_ids[:3])
                more = f" ほか+{len(basket_ids) - 3}件" if len(basket_ids) > 3 else ""
                st.markdown(f"🧺 **バスケット選択中: {len(basket_ids)}件**（表示中 {len(filtered)}件）  \n{chips}{more}")
            else:
                st.markdown(f"📋 表示中: **{len(filtered)}件** ｜ 左端のチェックボックスで複数シグナルを掛け合わせ選択できます。")
        with b_col2:
            send_basket = st.button(
                f"➡️ 選択 {len(basket_ids)}件をタブ2へ送る",
                type="primary",
                disabled=len(basket_ids) == 0,
                use_container_width=True,
                key="radar_send_basket_btn",
            )
        with b_col3:
            st.button(
                "🧹 選択クリア",
                disabled=len(basket_ids) == 0,
                use_container_width=True,
                on_click=_clear_basket,
                key="radar_clear_basket_btn",
            )

    if send_basket and basket_ids:
        chosen = [id_map[tid] for tid in basket_ids if tid in id_map]
        if chosen:
            st.session_state["pending_builder_payload"] = {
                "signals": chosen,
                "from_radar": True,
            }
            st.session_state["_pending_nav_tab"] = "🛠️ タブ2：3層スコープ＆メタ指令書ビルダー"
            st.rerun()

    if not filtered:
        st.info("現在のフィルタ条件に一致するシグナルがありません。クイック絞り込みや詳細フィルタを緩和してください。")
        return

    # ------------------------------------------------------------------
    # シグナルカード描画（最大30件・スコア帯カラーバッジ付き）
    # ------------------------------------------------------------------
    for r in filtered[:30]:
        tid = str(r.get("topic_id", "")).strip()
        orig = str(r.get("origin_type", ""))
        orig_lbl = ORIGIN_TYPE_LABELS.get(orig, orig)
        dir_lbl = ALERT_DIRECTION_LABELS.get(str(r.get("alert_direction", "NEUTRAL")), "")
        score_100 = safe_int(r.get("total_score_100"), safe_int(r.get("priority_score"), 3) * 18)
        disp_sc = r["_display_score"]
        gap_badge = " ｜ ⚡**逆張りギャップ**" if to_bool(r.get("is_gap_alert", False)) else ""
        watch_badge = f" ｜ 🔔**監視一致**(`{r.get('matched_watch_history_id')}`)" if str(r.get("matched_watch_history_id", "")).strip() else ""

        # チェックボックス初期値同期（ウィジェット描画前）
        chk_key = f"basket_chk_{tid}"
        if chk_key not in st.session_state:
            st.session_state[chk_key] = tid in basket_ids

        with st.container(border=True):
            top_l, top_r = st.columns([0.6, 9.4])
            top_l.checkbox(
                "選択",
                key=chk_key,
                on_change=_on_toggle_basket,
                args=(tid,),
                label_visibility="collapsed",
            )

            badge_md = score_tier_badge(disp_sc)
            top_r.markdown(
                f"{badge_md}（元スコア `{score_100}`） **{r.get('title', '(無題)')}**  \n"
                f"{orig_lbl} ｜ {dir_lbl}{gap_badge}{watch_badge}  \n"
                f"分類: `{r.get('category_l1', '')} ＞ {r.get('category_l2', '')}` ｜ 地域: `{r.get('region_scope', '全国')}` ｜ 検知日: `{str(r.get('detected_date', ''))[:10]}` ｜ 状態: `{r.get('status', 'NEW')}`"
            )
            if str(r.get("summary", "")).strip():
                st.write(str(r["summary"]))
            if str(r.get("why_now", "")).strip():
                st.caption(f"💡 今押さえるべき理由: {r['why_now']}")

            with st.expander("詳細根拠・4軸内訳・統計注意点・確定URL"):
                st.write(f"**4軸スコア内訳**: {_format_breakdown(r.get('score_breakdown_json'))}")
                if str(r.get("suggested_angle", "")).strip():
                    st.write(f"**推奨切り口**: {r['suggested_angle']}")
                if str(r.get("matched_macro_codes", "")).strip():
                    st.write(f"**関連マクロ統計ID**: `{r['matched_macro_codes']}`")
                if str(r.get("counterpart_series_ids", "")).strip():
                    st.write(f"**対照クロス検証推奨系列**: `{r['counterpart_series_ids']}`")
                if str(r.get("interpretation_pitfalls", "")).strip():
                    st.warning(f"⚠️ 解釈上の注意点: {r['interpretation_pitfalls']}")
                urls = extract_clean_urls(str(r.get("trigger_source_urls", "")))
                if urls:
                    st.markdown("**実測確定URL:**")
                    for u in urls:
                        note_g = " *(Googleニュース経由：一次報道再検索推奨)*" if is_google_news_redirect(u) else ""
                        st.markdown(f"- [{u}]({u}){note_g}")

                act1, act2, act3 = st.columns(3)
                if act1.button("🛠️ この1件だけでビルダーへ", key=f"single_send_{tid}", use_container_width=True):
                    st.session_state["pending_builder_payload"] = {"signals": [r], "from_radar": True}
                    st.session_state["_pending_nav_tab"] = "🛠️ タブ2：3層スコープ＆メタ指令書ビルダー"
                    st.rerun()
                if act2.button("📌 HOLD（保留）", key=f"hold_{tid}", use_container_width=True):
                    ok, msg = update_topic_status(tid, "HOLD")
                    (st.success if ok else st.error)(msg)
                    if ok:
                        st.rerun()
                if act3.button("📦 ARCHIVED（見送り）", key=f"arch_{tid}", use_container_width=True):
                    ok, msg = update_topic_status(tid, "ARCHIVED")
                    (st.success if ok else st.error)(msg)
                    if ok:
                        st.rerun()
