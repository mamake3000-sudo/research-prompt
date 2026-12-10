"""タブ3：生成履歴・定点観測（前回差分メタ指令書）＆翌朝パーソナル監視トリガー管理."""

from __future__ import annotations

from typing import Any, Dict

import pandas as pd
import streamlit as st

from config import today_jst_str
from services.db_router import extract_diff_updates_since_history
from services.meta_prompt_engine import build_six_layer_meta_instruction
from services.sheets_client import update_history_review_and_watch


def render_tab_history(hub_data: Dict[str, pd.DataFrame], cfg: Dict[str, Any]) -> None:
    """タブ3全体を描画する."""
    hist_df = hub_data.get("history", pd.DataFrame())
    snap_df = hub_data.get("snapshot", pd.DataFrame())
    topics_df = hub_data.get("topics", pd.DataFrame())
    templates_df = hub_data.get("templates", pd.DataFrame())

    st.subheader("🗂️ 生成履歴・定点観測 ＆ パーソナル監視トリガー管理")

    if hist_df is None or hist_df.empty:
        st.info("まだ生成履歴が保存されていません。タブ1またはタブ2で指令書を保存するとここへ蓄積されます。")
        return

    df = hist_df.copy().sort_values(by="created_at", ascending=False)

    # 検索・フィルタ
    fc1, fc2, fc3 = st.columns([2, 1.2, 1.2])
    kw = fc1.text_input("履歴検索（件名・カテゴリー・メモ・監視語）", key="hist_kw")
    kind_opts = ["すべて"] + sorted(
        k for k in df["output_kind"].astype(str).unique().tolist() if k.strip()
    )
    sel_kind = fc2.selectbox("出力種別", options=kind_opts, key="hist_kind")
    only_due = fc3.checkbox("定点見直し期限到来のみ表示", value=False, key="hist_due_only")

    today_str = today_jst_str()
    rows = df.to_dict(orient="records")
    filtered = []
    for r in rows:
        if sel_kind != "すべて" and str(r.get("output_kind", "")).strip() != sel_kind:
            continue
        if only_due:
            rev = str(r.get("next_review_date", "")).strip()[:10]
            if not rev or rev > today_str:
                continue
        if kw.strip():
            hay = " ".join(
                str(r.get(k, "") or "")
                for k in ("theme_title", "category_l1", "category_l2", "memo", "watch_series_ids", "watch_keywords")
            ).lower()
            if kw.strip().lower() not in hay:
                continue
        filtered.append(r)

    st.caption(f"履歴件数: **{len(filtered)}件**（全{len(rows)}件中）")

    for r in filtered[:25]:
        hid = str(r.get("history_id", "")).strip()
        rev_d = str(r.get("next_review_date", "")).strip()[:10]
        due_badge = " 🔔【見直し期限到来】" if (rev_d and rev_d <= today_str) else ""
        watch_s = str(r.get("watch_series_ids", "")).strip()
        watch_k = str(r.get("watch_keywords", "")).strip()
        watch_badge = " 👁️監視中" if (watch_s or watch_k) else ""

        header_lbl = (
            f"{r.get('created_at', '')} ｜ {r.get('theme_title', '(無題)')} "
            f"[{r.get('output_kind') or r.get('target_tool', '')}]{due_badge}{watch_badge}"
        )
        with st.expander(header_lbl):
            st.markdown(
                f"- **履歴ID**: `{hid}` ｜ **基準日**: `{r.get('base_date', '')}` ｜ **視点**: `{r.get('persona', '')}` ｜ **深度**: `{r.get('depth_level', '')}`\n"
                f"- **カテゴリー**: `{r.get('category_l1', '')} ＞ {r.get('category_l2', '')}` ｜ **地域**: `{r.get('region_path', '全国')}`\n"
                f"- **監視トリガー**: 統計ID=`{watch_s or '未設定'}` / キーワード=`{watch_k or '未設定'}`"
            )
            if str(r.get("report_doc_url", "")).strip():
                url = str(r["report_doc_url"]).strip()
                st.markdown(f"- **完成レポートURL**: [{url}]({url})")

            prompt_body = str(r.get("generated_prompt", ""))
            st.code(prompt_body, language="markdown")
            st.download_button(
                "📥 保存済み指令書を .md ダウンロード",
                data=prompt_body.encode("utf-8"),
                file_name=f"{hid}.md",
                mime="text/markdown",
                key=f"dl_{hid}",
            )

            # 成果物URL・メモ・監視トリガー編集フォーム
            with st.form(key=f"edit_hist_{hid}"):
                st.markdown("**成果物リンク・メモ・翌朝監視トリガーの更新**")
                ec1, ec2 = st.columns(2)
                new_doc_url = ec1.text_input("完成レポートURL（Google Docs等）", value=str(r.get("report_doc_url", "")))
                new_rev_date = ec2.text_input("次回見直し予定日（YYYY-MM-DD）", value=rev_d)
                ec3, ec4 = st.columns(2)
                new_watch_s = ec3.text_input("監視する統計 Series_ID（カンマ区切り）", value=watch_s)
                new_watch_k = ec4.text_input("監視するキーワード（カンマ区切り）", value=watch_k)
                new_memo = st.text_area("振り返りメモ", value=str(r.get("memo", "")), height=70)
                if st.form_submit_button("💾 更新を保存"):
                    ok, msg = update_history_review_and_watch(
                        history_id=hid,
                        report_doc_url=new_doc_url,
                        next_review_date=new_rev_date,
                        memo=new_memo,
                        watch_series_ids=new_watch_s,
                        watch_keywords=new_watch_k,
                    )
                    (st.success if ok else st.error)(msg)
                    if ok:
                        st.rerun()

            # 定点観測：前回調査からの差分メタ指令書を生成
            if st.button("🔄 前回調査からの差分・定点観測メタ指令書を生成", key=f"diff_btn_{hid}", use_container_width=True):
                diff_data = extract_diff_updates_since_history(r, snap_df, topics_df)
                diff_res = build_six_layer_meta_instruction(
                    persona=str(r.get("persona") or cfg["persona"]),
                    depth_level=str(r.get("depth_level") or cfg["depth_level"]),
                    target_tool=cfg["target_tool"],
                    meta_mode=cfg["meta_mode"],
                    verbosity=cfg["verbosity"],
                    category_l1=str(r.get("category_l1", "")),
                    category_l2=str(r.get("category_l2", "")),
                    angle="前回調査からの構造変化・前提検証",
                    theme_title=f"【定点差分】{r.get('theme_title', '')}",
                    user_memo=f"前回メモ: {r.get('memo', '')}",
                    basket_signals=diff_data["new_signals"],
                    region_meta=None,
                    include_region_details=False,
                    priority_notebooks=diff_data.get("prev_notebooks", []),
                    layer1_docs=diff_data["new_docs"][:5],
                    layer2_docs=diff_data["new_docs"][5:10],
                    layer3_docs=[],
                    macro_series=[],
                    counterpart_series_ids=[],
                    pitfall_notes=[],
                    selected_guardrail_ids=cfg["selected_guardrails"],
                    templates_df=templates_df,
                    diff_context={
                        "parent_history_id": hid,
                        "since_date": diff_data["since_date"],
                        "parent_theme_title": str(r.get("theme_title", "")),
                    },
                )
                st.session_state[f"diff_out_{hid}"] = (diff_res, diff_data)

            if st.session_state.get(f"diff_out_{hid}"):
                diff_res, diff_data = st.session_state[f"diff_out_{hid}"]
                st.success(
                    f"前回（{diff_data['since_date']}）以降の差分を抽出しました："
                    f"新着DB資料 {len(diff_data['new_docs'])}件 / 新規シグナル {len(diff_data['new_signals'])}件"
                )
                st.code(diff_res["prompt"], language="markdown")
                st.download_button(
                    "📥 定点観測差分メタ指令書を .md ダウンロード",
                    data=diff_res["prompt"].encode("utf-8"),
                    file_name=f"diff_{hid}_{today_jst_str()}.md",
                    mime="text/markdown",
                    key=f"dl_diff_{hid}",
                )
