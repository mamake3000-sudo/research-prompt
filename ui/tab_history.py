"""タブ3：生成履歴・定点観測ポートフォリオ俯瞰＆差分メタ指令書生成."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict

import pandas as pd
import streamlit as st

from config import now_jst, safe_int, today_jst_str
from services.db_router import extract_diff_updates_since_history
from services.meta_prompt_engine import build_six_layer_meta_instruction
from services.sheets_client import (
    append_generation_history,
    build_history_id,
    update_history_review_and_watch,
)


def render_tab_history(hub_data: Dict[str, pd.DataFrame], cfg: Dict[str, Any]) -> None:
    """タブ3全体を描画する."""
    hist_df = hub_data.get("history", pd.DataFrame())
    snap_df = hub_data.get("snapshot", pd.DataFrame())
    topics_df = hub_data.get("topics", pd.DataFrame())
    templates_df = hub_data.get("templates", pd.DataFrame())
    regions_df = hub_data.get("regions", pd.DataFrame())
    registry_df = hub_data.get("registry", pd.DataFrame())
    assets_df = hub_data.get("assets", pd.DataFrame())

    # v2.2.0: 08_Report_Asset_Ledger の source_history_id 紐づきマップを構築
    assets_by_hid: Dict[str, list] = {}
    if assets_df is not None and not assets_df.empty and "source_history_id" in assets_df.columns:
        for _, arow in assets_df.iterrows():
            shid = str(arow.get("source_history_id", "") or "").strip()
            if shid:
                assets_by_hid.setdefault(shid, []).append(arow.to_dict())
        for shid, alist in assets_by_hid.items():
            alist.sort(
                key=lambda x: (
                    1 if str(x.get("status", "")).upper() == "ACTIVE" else 0,
                    safe_int(x.get("revision_no"), 1),
                    str(x.get("as_of_date", "")),
                ),
                reverse=True,
            )

    st.subheader("🗂️ 生成履歴・定点観測ポートフォリオ ＆ パーソナル監視トリガー管理")

    if hist_df is None or hist_df.empty:
        st.info("まだ生成履歴が保存されていません。タブ1またはタブ2で指令書を保存するとここへ蓄積されます。")
        return

    df = hist_df.copy().sort_values(by="created_at", ascending=False)
    today_str = today_jst_str()
    soon_str = (now_jst() + timedelta(days=7)).strftime("%Y-%m-%d")
    rows = df.to_dict(orient="records")

    # ------------------------------------------------------------------
    # UI改善④: 定点観測ポートフォリオ俯瞰ボード
    # ------------------------------------------------------------------
    due_cnt = sum(1 for r in rows if str(r.get("next_review_date", "")).strip()[:10] and str(r.get("next_review_date", "")).strip()[:10] <= today_str)
    soon_cnt = sum(
        1 for r in rows
        if today_str < str(r.get("next_review_date", "")).strip()[:10] <= soon_str
    )
    watch_cnt = sum(1 for r in rows if str(r.get("watch_series_ids", "")).strip() or str(r.get("watch_keywords", "")).strip())
    doc_cnt = sum(1 for r in rows if str(r.get("report_doc_url", "")).strip())

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("総履歴・トラック数", f"{len(rows)}件")
    k2.metric("🔔 見直し期限到来", f"{due_cnt}件")
    k3.metric("⏳ 7日以内に見直し", f"{soon_cnt}件")
    k4.metric("👁️ 監視中 / レポート有", f"{watch_cnt}件 / {doc_cnt}件")

    overview_rows = []
    for r in rows[:25]:
        rev = str(r.get("next_review_date", "")).strip()[:10]
        if rev and rev <= today_str:
            st_lbl = "🔔 期限到来"
        elif rev and rev <= soon_str:
            st_lbl = "⏳ 7日以内"
        elif rev:
            st_lbl = "🟢 稼働中"
        else:
            st_lbl = "⚪ 単発"
        overview_rows.append({
            "状態": st_lbl,
            "次回見直し日": rev or "-",
            "件名": str(r.get("theme_title", "(無題)")),
            "中分類": str(r.get("category_l2", "")),
            "地域": str(r.get("region_path", "全国") or "全国"),
            "監視": "👁️" if (str(r.get("watch_series_ids", "")).strip() or str(r.get("watch_keywords", "")).strip()) else "-",
            "レポート": "📄" if str(r.get("report_doc_url", "")).strip() else "-",
            "資産庫": f"📚{len(assets_by_hid[str(r.get('history_id', '')).strip()])}件" if str(r.get("history_id", "")).strip() in assets_by_hid else "-",
        })
    with st.expander("📊 定点観測ポートフォリオ一覧表（直近25件俯瞰）", expanded=True):
        st.dataframe(pd.DataFrame(overview_rows), hide_index=True, use_container_width=True)

    # 検索・フィルタ
    fc1, fc2, fc3 = st.columns([2, 1.2, 1.2])
    kw = fc1.text_input("履歴検索（件名・カテゴリー・メモ・監視語）", key="hist_kw")
    kind_opts = ["すべて"] + sorted(
        k for k in df["output_kind"].astype(str).unique().tolist() if k.strip()
    )
    sel_kind = fc2.selectbox("出力種別", options=kind_opts, key="hist_kind")
    only_due = fc3.checkbox("定点見直し期限到来のみ表示", value=False, key="hist_due_only")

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

    st.caption(f"表示件数: **{len(filtered)}件**（全{len(rows)}件中）")

    for r in filtered[:25]:
        hid = str(r.get("history_id", "")).strip()
        rev_d = str(r.get("next_review_date", "")).strip()[:10]
        due_badge = " 🔔【見直し期限到来】" if (rev_d and rev_d <= today_str) else ""
        watch_s = str(r.get("watch_series_ids", "")).strip()
        watch_k = str(r.get("watch_keywords", "")).strip()
        watch_badge = " 👁️監視中" if (watch_s or watch_k) else ""

        header_lbl = (
            f"{str(r.get('created_at', ''))[:16]} ｜ {r.get('theme_title', '(無題)')} "
            f"[{r.get('output_kind') or r.get('target_tool', '')}]{due_badge}{watch_badge}"
        )
        with st.expander(header_lbl):
            st.markdown(
                f"- **履歴ID**: `{hid}` ｜ **基準日**: `{str(r.get('base_date', ''))[:10]}` ｜ **視点**: `{r.get('persona', '')}` ｜ **深度**: `{r.get('depth_level', '')}`\n"
                f"- **カテゴリー**: `{r.get('category_l1', '')} ＞ {r.get('category_l2', '')}` ｜ **地域**: `{r.get('region_path', '全国')}`\n"
                f"- **監視トリガー**: 統計ID=`{watch_s or '未設定'}` / キーワード=`{watch_k or '未設定'}`"
            )
            if str(r.get("report_doc_url", "")).strip():
                url = str(r["report_doc_url"]).strip()
                st.markdown(f"- **完成レポートURL**: [{url}]({url})")
            linked_assets = assets_by_hid.get(hid, [])
            if linked_assets:
                latest_a = linked_assets[0]
                latest_rev = safe_int(latest_a.get("revision_no"), 1)
                latest_url = str(latest_a.get("report_doc_url", "") or "").strip()
                link_part = f" ｜ [最新Docを開く]({latest_url})" if latest_url else ""
                st.markdown(
                    f"- **📚 資産庫登録済レポート（`08_Report_Asset_Ledger`）**: "
                    f"**{len(linked_assets)}件**（最新: `{latest_a.get('report_id', '')}` Rev.{latest_rev} / "
                    f"{str(latest_a.get('as_of_date', ''))[:10]}）{link_part}"
                )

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

            # S-5修正＋UI改善④: 定点差分メタ指令書生成 ＆ タブ2ビルダーへの引き継ぎ
            da1, da2 = st.columns(2)
            with da1:
                gen_diff = st.button(
                    "🔄 前回調査からの差分・定点観測メタ指令書を即時生成",
                    key=f"diff_btn_{hid}",
                    type="primary",
                    use_container_width=True,
                )
            with da2:
                open_in_bld = st.button(
                    "🛠️ この定点観測をタブ2ビルダーで開く（NB・資料を微調整）",
                    key=f"diff_bld_{hid}",
                    use_container_width=True,
                )

            if open_in_bld:
                diff_data = extract_diff_updates_since_history(
                    r, snap_df, topics_df, regions_df=regions_df, registry_df=registry_df
                )
                st.session_state["pending_builder_payload"] = {
                    "signals": diff_data["new_signals"],
                    "diff_context": {
                        "parent_history_id": hid,
                        "since_date": diff_data["since_date"],
                        "parent_theme_title": str(r.get("theme_title", "")),
                    },
                    "override_category_l1": str(r.get("category_l1", "")),
                    "override_category_l2": str(r.get("category_l2", "")),
                    "override_region_path": str(r.get("region_path", "全国")),
                    "override_notebooks": diff_data.get("prev_notebooks", []),
                    "override_theme_title": f"【定点差分】{r.get('theme_title', '')}",
                    "override_user_memo": f"前回メモ: {r.get('memo', '')}",
                    "override_watch_series": watch_s,
                    "override_watch_keywords": watch_k,
                }
                st.session_state["_pending_nav_tab"] = "🛠️ タブ2：3層スコープ＆メタ指令書ビルダー"
                st.rerun()

            if gen_diff:
                diff_data = extract_diff_updates_since_history(
                    r, snap_df, topics_df, regions_df=regions_df, registry_df=registry_df
                )
                reg_meta = diff_data.get("region_meta")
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
                    region_meta=reg_meta,
                    include_region_details=bool(reg_meta),
                    priority_notebooks=diff_data.get("prev_notebooks", []),
                    layer1_docs=diff_data["new_docs"][:5],
                    layer2_docs=diff_data["new_docs"][5:10],
                    layer3_docs=[],
                    macro_series=diff_data.get("watch_macro_series", []),
                    counterpart_series_ids=diff_data.get("counterpart_series_ids", []),
                    pitfall_notes=diff_data.get("pitfall_notes", []),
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
                    f"新着DB資料 {len(diff_data['new_docs'])}件 / 監視統計 {len(diff_data.get('watch_macro_series', []))}系列 / "
                    f"新規シグナル {len(diff_data['new_signals'])}件"
                )
                st.code(diff_res["prompt"], language="markdown")
                dc1, dc2 = st.columns(2)
                with dc1:
                    st.download_button(
                        "📥 定点観測差分メタ指令書を .md ダウンロード",
                        data=diff_res["prompt"].encode("utf-8"),
                        file_name=f"diff_{hid}_{today_jst_str()}.md",
                        mime="text/markdown",
                        key=f"dl_diff_{hid}",
                        use_container_width=True,
                    )
                with dc2:
                    if st.button("💾 この差分指令書を履歴へ保存", key=f"save_diff_{hid}", use_container_width=True):
                        new_hid = build_history_id()
                        ok, msg, _ = append_generation_history({
                            "history_id": new_hid,
                            "created_at": now_jst().strftime("%Y-%m-%d %H:%M:%S"),
                            "base_date": today_jst_str(),
                            "source_topic_id": ",".join(str(s.get("topic_id", "")) for s in diff_data["new_signals"]),
                            "parent_history_id": hid,
                            "persona": str(r.get("persona") or cfg["persona"]),
                            "target_tool": cfg["target_tool"],
                            "depth_level": str(r.get("depth_level") or cfg["depth_level"]),
                            "category_l1": str(r.get("category_l1", "")),
                            "category_l2": str(r.get("category_l2", "")),
                            "region_path": str(r.get("region_path", "全国")),
                            "theme_title": f"【定点差分】{r.get('theme_title', '')}",
                            "selected_sources_json": {
                                "priority_notebooks": diff_data.get("prev_notebooks", []),
                                "layer1_ids": [str(d.get("snapshot_id", "")) for d in diff_data["new_docs"][:5]],
                                "macro_ids": [str(m.get("doc_or_series_id", "")) for m in diff_data.get("watch_macro_series", [])],
                            },
                            "generated_prompt": diff_res["prompt"],
                            "notebook_preload_urls": "\n".join(diff_res.get("preload_urls", [])),
                            "report_doc_url": "",
                            "next_review_date": (now_jst() + timedelta(days=30)).strftime("%Y-%m-%d"),
                            "memo": f"親履歴 {hid} からの定点差分アップデート",
                            "output_kind": "DIFF_MONITOR",
                            "watch_series_ids": watch_s,
                            "watch_keywords": watch_k,
                        })
                        (st.success if ok else st.error)(msg)
