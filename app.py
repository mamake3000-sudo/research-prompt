"""Research Prompt Hub v2.0.2 — Streamlit メインエントリポイント."""

from __future__ import annotations

import streamlit as st

from config import APP_TITLE, APP_VERSION, SCENE_PRESETS
from services.auth import require_authentication
from services.sheets_client import load_all_hub_sheets
from ui.sidebar import render_sidebar
from ui.tab_builder import render_tab_builder
from ui.tab_history import render_tab_history
from ui.tab_radar import render_tab_radar

st.set_page_config(
    page_title=APP_TITLE,
    page_icon="🧭",
    layout="wide",
    initial_sidebar_state="expanded",
)

NAV_TABS = [
    "📡 タブ1：広域シグナル・レーダー＆テーマ選定",
    "🛠️ タブ2：3層スコープ＆メタ指令書ビルダー",
    "🗂️ タブ3：生成履歴・定点観測＆監視トリガー",
]


def _apply_scene_preset_before_sidebar(preset_key: str) -> None:
    preset = SCENE_PRESETS.get(preset_key)
    if not preset:
        return
    st.session_state["cfg_persona"] = preset["persona"]
    st.session_state["cfg_depth"] = preset["depth_level"]
    st.session_state["cfg_target_tool"] = preset["target_tool"]
    st.session_state["cfg_meta_mode"] = preset["meta_mode"]
    st.session_state["cfg_verbosity"] = preset["verbosity"]
    st.session_state["bld_use_region"] = bool(preset["region_on"])
    st.session_state["_last_gr_combo"] = ""  # ガードレール再同期トリガー
    if preset.get("trigger_topic_selector"):
        st.session_state["_auto_trigger_topic_selector"] = True
        st.session_state["active_nav_tab"] = NAV_TABS[0]


def main() -> None:
    auth_user = require_authentication()

    # プリセット適用の遅延反映（サイドバーウィジェット描画前）
    pending_preset = st.session_state.pop("_pending_scene_preset", None)
    if pending_preset:
        _apply_scene_preset_before_sidebar(pending_preset)

    try:
        hub_data = load_all_hub_sheets()
    except Exception as exc:
        st.error(
            "ハブ・スプレッドシート（Research_Prompt_Hub_DB）の読み込みに失敗しました。\n\n"
            f"詳細: {exc}\n\n"
            "確認事項: `.streamlit/secrets.toml` の `hub_spreadsheet_id` とサービスアカウントの共有権限（編集者）を確認してください。"
        )
        st.stop()

    cfg = render_sidebar(hub_data, auth_user)

    st.title(f"🧭 Research Prompt Hub `v{APP_VERSION}`")
    st.caption("保有6大DB × 25公式RSS × YouTube19ch × 統計異常5類型 → Google AI Pro 向けメタ指令書ビルダー（完全無料・API消費ゼロ）")

    # シーン別ワンクリック・プリセット4種
    p_cols = st.columns(len(SCENE_PRESETS))
    for col, (pkey, pmeta) in zip(p_cols, SCENE_PRESETS.items()):
        if col.button(pmeta["label"], help=pmeta["desc"], use_container_width=True, key=f"preset_{pkey}"):
            st.session_state["_pending_scene_preset"] = pkey
            st.rerun()

    # ナビゲーション（タブ1→タブ2のプログラマティック遷移：ウィジェット描画前に遅延反映）
    pending_nav = st.session_state.pop("_pending_nav_tab", None)
    if pending_nav in NAV_TABS:
        st.session_state["active_nav_tab"] = pending_nav
    if st.session_state.get("active_nav_tab") not in NAV_TABS:
        st.session_state["active_nav_tab"] = NAV_TABS[0]

    active_tab = st.radio(
        "画面切替",
        options=NAV_TABS,
        horizontal=True,
        label_visibility="collapsed",
        key="active_nav_tab",
    )
    st.divider()

    if active_tab == NAV_TABS[0]:
        render_tab_radar(hub_data, cfg)
    elif active_tab == NAV_TABS[1]:
        render_tab_builder(hub_data, cfg)
    else:
        render_tab_history(hub_data, cfg)


if __name__ == "__main__":
    main()
