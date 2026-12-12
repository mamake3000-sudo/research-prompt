"""共通UIウィジェットヘルパー（ピル選択の互換フォールバック・スコアバッジ整形）."""

from __future__ import annotations

from typing import Callable, List, Optional

import streamlit as st


def single_pill_selector(
    label: str,
    options: List[str],
    key: str,
    format_func: Optional[Callable[[str], str]] = None,
    label_visibility: str = "visible",
) -> str:
    """Streamlit 1.40+ の st.pills が利用可能なら単一選択ピルを描画し、未対応環境では horizontal radio へフォールバックする."""
    if not options:
        return ""
    if st.session_state.get(key) not in options:
        st.session_state[key] = options[0]

    fmt = format_func or (lambda x: x)
    if hasattr(st, "pills"):
        val = st.pills(
            label,
            options=options,
            selection_mode="single",
            format_func=fmt,
            key=key,
            label_visibility=label_visibility,
        )
        # ピル再クリックで None になった場合は先頭要素へ安全フォールバック
        if val not in options:
            return options[0]
        return val

    return st.radio(
        label,
        options=options,
        horizontal=True,
        format_func=fmt,
        key=key,
        label_visibility=label_visibility,
    )


def score_tier_badge(score: int) -> str:
    """スコア帯に応じた視認性の高いカラーバッジを返す."""
    if score >= 80:
        return f"🔴 **{score}点**"
    if score >= 65:
        return f"🟠 **{score}点**"
    if score >= 50:
        return f"🔵 **{score}点**"
    return f"⚪ {score}点"
