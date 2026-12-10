"""タブ1：広域シグナル・レーダー＆意思決定支援（テーマ未決定モード種別A＋複数シグナルバスケット選択）."""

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
from services.db_router import compute_persona_display_score
from services.meta_prompt_engine import build_topic_selector_instruction, extract_clean_urls, is_google_news_redirect
from services.sheets_client import (
    append_generation_history,
    build_history_id,
    update_topic_status,
)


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


def render_tab_radar(hub_data: Dict[str, pd.DataFrame], cfg: Dict[str, Any]) -> None:
    """タブ1全体を描画する."""
    topics_df = hub_data.get("topics", pd.DataFrame())
    templates_df = hub_data.get("templates", pd.DataFrame())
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

    # 視点別非破壊スコアで並べ替え（シート値は変更しない）
    for r in all_rows:
        r["_display_score"] = compute_persona_display_score(r, persona)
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
        stat_cnt = sum(1 for r in new_rows if str(r.get("origin_type", "")) in ("STAT_ALERT", "UPCOMING_EVENT", "MARKET_SIGNAL_ALERT"))
        gap_cnt = sum(1 for r in new_rows if to_bool(r.get("is_gap_alert", False)))
        m3.metric("統計異常・先回り・株式", f"{stat_cnt}件")
        m4.metric("⚡ 逆張りギャップ", f"{gap_cnt}件")

        auto_trigger = bool(st.session_state.pop("_auto_trigger_topic_selector", False))
        col_btn1, col_btn2 = st.columns([2, 1])
        with col_btn1:
            gen_selector = st.button(
                "🤖 AIに今日の調査テーマを5案提案させる（種別A 指令書生成・API消費ゼロ）",
                type="primary",
                use_container_width=True,
            )
        with col_btn2:
            if st.button("🧹 選択バスケットを空にする", use_container_width=True):
                st.session_state["radar_basket_ids"] = []
                st.rerun()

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
    # 下部：4系統シグナル・絞り込み＆複数バスケット選択
    # ------------------------------------------------------------------
    st.markdown("#### 🔎 4系統シグナル一覧 ＆ 複数バスケット選択")

    f1, f2, f3, f4 = st.columns([2, 1.4, 1.2, 1.4])
    all_origins = list(ORIGIN_TYPE_LABELS.keys())
    sel_origins = f1.multiselect(
        "系統フィルタ",
        options=all_origins,
        default=["STAT_ALERT", "UPCOMING_EVENT", "MARKET_SIGNAL_ALERT", "GAP_ALERT", "DB_NEW_ARRIVAL", "EXT_TREND"],
        format_func=lambda k: ORIGIN_TYPE_LABELS.get(k, k),
    )
    sel_statuses = f2.multiselect("ステータス", options=["NEW", "HOLD", "USED", "ARCHIVED"], default=["NEW", "HOLD"])
    min_score = f3.slider("最低スコア", min_value=0, max_value=100, value=0, step=5)
    lookback_days = f4.selectbox("検知期間", options=[3, 7, 14, 30, 90], index=2, format_func=lambda d: f"直近{d}日以内")

    kw_query = st.text_input("キーワード検索（見出し・要約・統計ID・カテゴリー）", placeholder="例: 日銀, 関税, 自動車, JP_CPI_CORE")

    cutoff_str = (now_jst() - timedelta(days=int(lookback_days))).strftime("%Y-%m-%d")
    filtered: List[Dict[str, Any]] = []
    for r in all_rows:
        st_val = str(r.get("status", "NEW")).upper()
        if sel_statuses and st_val not in sel_statuses:
            continue
        orig = str(r.get("origin_type", "")).upper()
        if sel_origins and orig not in sel_origins:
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

    # バスケット選択状態管理
    if "radar_basket_ids" not in st.session_state:
        st.session_state["radar_basket_ids"] = []
    basket_ids: List[str] = list(st.session_state["radar_basket_ids"])

    # バスケット転送アクションバー
    b_col1, b_col2 = st.columns([3, 1.5])
    with b_col1:
        st.caption(f"表示中: **{len(filtered)}件** ｜ 現在のバスケット選択: **{len(basket_ids)}件**（複数掛け合わせ可能）")
    with b_col2:
        send_basket = st.button(
            f"➡️ 選択した {len(basket_ids)}件をタブ2ビルダーへ送る",
            type="primary",
            disabled=len(basket_ids) == 0,
            use_container_width=True,
        )

    if send_basket and basket_ids:
        id_map = {str(r.get("topic_id", "")): r for r in all_rows}
        chosen = [id_map[tid] for tid in basket_ids if tid in id_map]
        if chosen:
            st.session_state["pending_builder_payload"] = {
                "signals": chosen,
                "from_radar": True,
            }
            st.session_state["_pending_nav_tab"] = "🛠️ タブ2：3層スコープ＆メタ指令書ビルダー"
            st.rerun()

    if not filtered:
        st.info("現在のフィルタ条件に一致するシグナルがありません。フィルタ条件を緩和してください。")
        return

    # シグナルカード描画（最大30件）
    for r in filtered[:30]:
        tid = str(r.get("topic_id", "")).strip()
        orig = str(r.get("origin_type", ""))
        orig_lbl = ORIGIN_TYPE_LABELS.get(orig, orig)
        dir_lbl = ALERT_DIRECTION_LABELS.get(str(r.get("alert_direction", "NEUTRAL")), "")
        score_100 = safe_int(r.get("total_score_100"), safe_int(r.get("priority_score"), 3) * 18)
        disp_sc = r["_display_score"]
        stars = "★" * max(1, min(5, safe_int(r.get("priority_score"), 3)))
        gap_badge = " ⚡逆張りギャップ" if to_bool(r.get("is_gap_alert", False)) else ""
        watch_badge = f" 🔔監視一致({r.get('matched_watch_history_id')})" if str(r.get("matched_watch_history_id", "")).strip() else ""

        with st.container(border=True):
            top_l, top_r = st.columns([0.8, 9.2])
            checked = top_l.checkbox(
                "選択",
                value=(tid in basket_ids),
                key=f"basket_chk_{tid}",
                label_visibility="collapsed",
            )
            if checked and tid not in basket_ids:
                basket_ids.append(tid)
                st.session_state["radar_basket_ids"] = basket_ids
            elif not checked and tid in basket_ids:
                basket_ids.remove(tid)
                st.session_state["radar_basket_ids"] = basket_ids

            top_r.markdown(
                f"**{r.get('title', '(無題)')}**  \n"
                f"`{score_100}点`（視点補正 `{disp_sc}` / {stars}） ｜ {orig_lbl} ｜ {dir_lbl}{gap_badge}{watch_badge}  \n"
                f"分類: `{r.get('category_l1', '')} ＞ {r.get('category_l2', '')}` ｜ 地域: `{r.get('region_scope', '全国')}` ｜ 検知日: `{r.get('detected_date', '')}` ｜ 状態: `{r.get('status', 'NEW')}`"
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
