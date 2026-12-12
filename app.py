"""Research Prompt Hub v2.2.1 — Streamlit メインエントリポイント."""

from __future__ import annotations

import streamlit as st

from config import (
    APP_TITLE,
    APP_VERSION,
    DEPTH_OPTIONS,
    PERSONA_OPTIONS,
    SCENE_PRESETS,
    TARGET_ENV_OPTIONS,
)
from services.auth import require_authentication
from services.sheets_client import load_all_hub_sheets
from ui.sidebar import render_sidebar
from ui.tab_assets import render_tab_assets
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
    "📚 タブ4：レポート＆最終プロンプト資産庫",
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
    st.session_state["_sync_region_quick_from_preset"] = True
    st.session_state["_last_gr_combo"] = ""  # ガードレール再同期トリガー
    if preset.get("trigger_topic_selector"):
        st.session_state["_auto_trigger_topic_selector"] = True
        st.session_state["active_nav_tab"] = NAV_TABS[0]


def _apply_pending_sidebar_overrides_before_sidebar() -> None:
    """S-3: タブ間引継ペイロード内の視点・深度・実行環境をサイドバー描画前に安全反映して消費する."""
    payload = st.session_state.get("pending_builder_payload")
    if not isinstance(payload, dict):
        return
    applied = False
    ov_persona = payload.pop("override_persona", None)
    if ov_persona in PERSONA_OPTIONS:
        st.session_state["cfg_persona"] = ov_persona
        applied = True
    ov_depth = payload.pop("override_depth", None)
    if ov_depth in DEPTH_OPTIONS:
        st.session_state["cfg_depth"] = ov_depth
        applied = True
    ov_tool = payload.pop("override_target_tool", None)
    if ov_tool in TARGET_ENV_OPTIONS:
        st.session_state["cfg_target_tool"] = ov_tool
        applied = True
    if applied:
        st.session_state["_last_gr_combo"] = ""


def main() -> None:
    auth_user = require_authentication()

    # プリセット適用の遅延反映（サイドバーウィジェット描画前）
    pending_preset = st.session_state.pop("_pending_scene_preset", None)
    if pending_preset:
        _apply_scene_preset_before_sidebar(pending_preset)

    # S-3: タブ4②→タブ2等の条件フル引き継ぎ（視点・深度・実行環境）をサイドバー描画前に反映
    _apply_pending_sidebar_overrides_before_sidebar()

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
    fm = cfg.get("freshness_metrics", {})
    active_dbs = fm.get("active_db_count", 0)
    ext_rss = fm.get("external_rss_count", 0)

    st.title(f"🧭 Research Prompt Hub `v{APP_VERSION}`")
    st.caption(
        f"保有有効DB {active_dbs}系統 × 公式RSS/Atom {ext_rss}件 × YouTube19ch × 統計異常5類型 → "
        "Google AI Pro 向けメタ指令書ビルダー（完全無料・API消費ゼロ）"
    )

    # シーン別ワンクリック・プリセット4種
    p_cols = st.columns(len(SCENE_PRESETS))
    for col, (pkey, pmeta) in zip(p_cols, SCENE_PRESETS.items()):
        if col.button(pmeta["label"], help=pmeta["desc"], use_container_width=True, key=f"preset_{pkey}"):
            st.session_state["_pending_scene_preset"] = pkey
            st.rerun()

    # ナビゲーション（タブ間プログラマティック遷移：ウィジェット描画前に遅延反映）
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
    elif active_tab == NAV_TABS[2]:
        render_tab_history(hub_data, cfg)
    else:
        render_tab_assets(hub_data, cfg)


if __name__ == "__main__":
    main()
