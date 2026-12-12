"""共通サイドバーUI（鮮度メトリクス・異常検知・共通設定・テンプレート連動ガードレール）."""

from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from config import (
    APP_VERSION,
    CONFIDENTIALITY_NOTICE,
    DEPTH_OPTIONS,
    META_MODE_OPTIONS,
    PERSONA_OPTIONS,
    TARGET_ENV_OPTIONS,
    VERBOSITY_OPTIONS,
    parse_csv_tokens,
)
from services.meta_prompt_engine import get_guardrail_rows
from services.sheets_client import clear_hub_cache, get_hub_freshness_metrics


def _sync_default_guardrails_if_needed(
    templates_df: pd.DataFrame,
    meta_mode: str,
    persona: str,
) -> None:
    """進行モードまたは視点が切り替わったとき、04_Prompt_Templates の既定ガードレールを自動同期する."""
    combo_key = f"{meta_mode}|{persona}"
    if st.session_state.get("_last_gr_combo") == combo_key and "selected_guardrails" in st.session_state:
        return

    all_grs = get_guardrail_rows(templates_df)
    valid_ids = {str(g.get("template_id", "")) for g in all_grs}
    default_ids: List[str] = []

    if templates_df is not None and not templates_df.empty:
        sub = templates_df[
            (templates_df["target_tool"].astype(str).str.upper() == meta_mode.upper())
            & (templates_df["persona"].astype(str).str.upper() == persona.upper())
        ]
        if not sub.empty:
            raw_ids = parse_csv_tokens(sub.iloc[0].get("default_guardrail_ids", ""))
            default_ids = [gid for gid in raw_ids if gid in valid_ids]

    if not default_ids:
        default_ids = [
            gid for gid in ("GR_NO_GUESS_URL", "GR_INLINE_CITATION", "GR_RED_TEAM", "GR_DB_VS_WEB_SPLIT", "GR_SELF_AUDIT")
            if gid in valid_ids
        ]

    st.session_state["selected_guardrails"] = default_ids
    st.session_state["_last_gr_combo"] = combo_key


def render_sidebar(hub_data: Dict[str, pd.DataFrame], auth_user: str) -> Dict[str, Any]:
    """サイドバーを描画し、現在の共通設定辞書を返す."""
    with st.sidebar:
        st.markdown(f"### 🧭 Research Prompt Hub `v{APP_VERSION}`")
        st.caption(f"ログイン中: `{auth_user}` ｜ API消費ゼロ運用")

        # 1. データ鮮度・アラート概況（S-6: WARN/ERROR DBおよび外部RSS異常を明示）
        metrics = get_hub_freshness_metrics(hub_data)
        st.markdown("#### 📡 ハブDB鮮度・稼働状況")
        c1, c2 = st.columns(2)
        c1.metric("有効DB", f"{metrics['active_db_count']}件")
        c2.metric("索引スナップショット", f"{metrics['snapshot_count']}件")
        c3, c4 = st.columns(2)
        c3.metric("未処理シグナル", f"{metrics['new_signal_count']}件")
        c4.metric("Tier3未同期URL", f"{metrics['tier3_count']}件")
        c5, c6 = st.columns(2)
        c5.metric("📚 資産庫(ACTIVE)", f"{metrics.get('active_asset_count', 0)}件")
        c6.metric("⏰ 見直し期限到来", f"{metrics.get('due_asset_count', 0)}件")
        if metrics["gap_alert_count"] > 0:
            st.warning(f"⚡ 逆張りギャップ検知: {metrics['gap_alert_count']}件")

        warn_dbs = metrics.get("warn_dbs", [])
        err_exts = metrics.get("error_external_sources", [])
        if warn_dbs or err_exts:
            parts = []
            if warn_dbs:
                parts.append(f"DB同期注意 {len(warn_dbs)}件")
            if err_exts:
                parts.append(f"外部RSS異常 {len(err_exts)}件")
            with st.expander(f"⚠️ 稼働ヘルス注意（{' / '.join(parts)}）", expanded=False):
                if warn_dbs:
                    st.markdown("**DB同期持ち越し・エラー (`00_DB_Registry`)**")
                    for w in warn_dbs:
                        st.caption(f"- `{w['db_id']}` [{w['status']}]: {w['message'] or '詳細なし'}")
                if err_exts:
                    st.markdown("**外部ソース取得異常 (`07_External_Sources`)**")
                    for e in err_exts:
                        st.caption(f"- `{e['ext_id']}` ({e['source_name']}): {e['status']} {e['error_msg']}")

        st.caption(f"最終正常同期: {metrics['last_sync_at']}")

        if st.button("🔄 最新データを再読込（キャッシュ更新）", use_container_width=True):
            clear_hub_cache()
            st.rerun()

        st.divider()

        # 2. 共通調査設定（プリセット適用後のセッション値を安全反映）
        st.markdown("#### ⚙️ 調査コンテキスト共通設定")
        persona_keys = list(PERSONA_OPTIONS.keys())
        if st.session_state.get("cfg_persona") not in persona_keys:
            st.session_state["cfg_persona"] = "HYBRID"
        persona = st.selectbox(
            "視点（ペルソナ）",
            options=persona_keys,
            format_func=lambda k: PERSONA_OPTIONS[k],
            key="cfg_persona",
        )

        depth_keys = list(DEPTH_OPTIONS.keys())
        if st.session_state.get("cfg_depth") not in depth_keys:
            st.session_state["cfg_depth"] = "LV3"
        depth_level = st.selectbox(
            "分析深度",
            options=depth_keys,
            format_func=lambda k: DEPTH_OPTIONS[k],
            key="cfg_depth",
        )

        env_keys = list(TARGET_ENV_OPTIONS.keys())
        if st.session_state.get("cfg_target_tool") not in env_keys:
            st.session_state["cfg_target_tool"] = "DEEP_RESEARCH"
        target_tool = st.selectbox(
            "想定実行環境",
            options=env_keys,
            format_func=lambda k: TARGET_ENV_OPTIONS[k],
            key="cfg_target_tool",
        )

        mode_keys = list(META_MODE_OPTIONS.keys())
        if st.session_state.get("cfg_meta_mode") not in mode_keys:
            st.session_state["cfg_meta_mode"] = "META_DIALOGUE"
        meta_mode = st.radio(
            "AIへの指令モード",
            options=mode_keys,
            format_func=lambda k: "壁打ち精緻化（推奨）" if k == "META_DIALOGUE" else "即時起案（1回完結）",
            key="cfg_meta_mode",
        )

        verb_keys = list(VERBOSITY_OPTIONS.keys())
        if st.session_state.get("cfg_verbosity") not in verb_keys:
            st.session_state["cfg_verbosity"] = "STANDARD"
        verbosity = st.radio(
            "指令書の文字量制御",
            options=verb_keys,
            format_func=lambda k: "標準凝縮（3,000〜6,000字）" if k == "STANDARD" else "詳細フル展開",
            key="cfg_verbosity",
        )

        st.divider()

        # 3. 品質ガードレール＆自己監査（04_Prompt_Templates 連動）
        templates_df = hub_data.get("templates", pd.DataFrame())
        _sync_default_guardrails_if_needed(templates_df, meta_mode, persona)
        all_grs = get_guardrail_rows(templates_df)
        gr_id_to_name = {str(g["template_id"]): str(g.get("template_name", g["template_id"])) for g in all_grs}
        all_gr_ids = list(gr_id_to_name.keys())

        cur_gr = [g for g in st.session_state.get("selected_guardrails", []) if g in gr_id_to_name]
        st.session_state["selected_guardrails"] = cur_gr

        selected_guardrails = st.multiselect(
            "🛡️ 組み込む品質ガードレール＆自己監査",
            options=all_gr_ids,
            format_func=lambda gid: gr_id_to_name.get(gid, gid),
            key="selected_guardrails",
        )

        st.divider()
        st.info(CONFIDENTIALITY_NOTICE)

    return {
        "persona": persona,
        "depth_level": depth_level,
        "target_tool": target_tool,
        "meta_mode": meta_mode,
        "verbosity": verbosity,
        "selected_guardrails": selected_guardrails,
        "freshness_metrics": metrics,
    }
