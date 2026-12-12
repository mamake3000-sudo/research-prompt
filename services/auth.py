"""認証ゲート（SHA-256パスワードハッシュ比較 / 平文互換 / オプトイン式 Cloud Run IAP透過認証）."""

from __future__ import annotations

import hashlib
import hmac
from typing import Optional

import streamlit as st

from config import APP_VERSION, to_bool


def _get_iap_user_email() -> Optional[str]:
    """Cloud Run + IAP 配下でリクエストヘッダーから認証済みメールを取得する."""
    try:
        headers = st.context.headers
        if not headers:
            return None
        for key in ("X-Goog-Authenticated-User-Email", "x-goog-authenticated-user-email"):
            val = headers.get(key)
            if val:
                return str(val).replace("accounts.google.com:", "").strip()
    except Exception:
        return None
    return None


def verify_password(input_pw: str, expected_plain: str = "", expected_sha256: str = "") -> bool:
    """タイミング攻撃対策付きでパスワードを検証する（SHA-256優先、平文後方互換）."""
    if not input_pw:
        return False
    if expected_sha256:
        digest = hashlib.sha256(input_pw.encode("utf-8")).hexdigest().lower()
        return hmac.compare_digest(digest, expected_sha256.strip().lower())
    if expected_plain:
        return hmac.compare_digest(input_pw, expected_plain)
    return False


def require_authentication() -> str:
    """認証を通過した場合にユーザー識別子を返す。未認証時はログインフォームを表示して停止."""
    auth_cfg = {}
    try:
        auth_cfg = dict(st.secrets.get("auth", {}))
    except Exception:
        auth_cfg = {}

    # 1. Cloud Run IAP 透過認証（S-1対策: secrets.toml で trust_iap_header = true 明示時のみ有効化）
    trust_iap_header = to_bool(auth_cfg.get("trust_iap_header", False))
    if trust_iap_header:
        iap_email = _get_iap_user_email()
        if iap_email:
            st.session_state["authenticated"] = True
            st.session_state["auth_user"] = iap_email
            return iap_email

    expected_sha256 = str(auth_cfg.get("password_sha256", "")).strip()
    expected_plain = str(auth_cfg.get("password", "")).strip()
    allow_local_no_auth = to_bool(auth_cfg.get("allow_local_no_auth", False))

    # ローカル検証用の明示的バイパス（本番Secretsでは無効）
    if not expected_sha256 and not expected_plain:
        if allow_local_no_auth:
            st.session_state["authenticated"] = True
            st.session_state["auth_user"] = "local_dev"
            return "local_dev"
        st.error(
            "認証設定が見つかりません。`.streamlit/secrets.toml` の `[auth]` セクションに "
            "`password_sha256`（推奨）または `password` を設定してください。"
        )
        st.stop()

    if st.session_state.get("authenticated", False):
        return str(st.session_state.get("auth_user", "authorized_user"))

    st.title(f"🔐 Research Prompt Hub v{APP_VERSION} ログイン")
    st.caption("Google AI Pro 連携・調査対象絞り込み＆メタ指令書ビルダー（完全無料・API消費ゼロ運用）")
    with st.form("login_form", clear_on_submit=False):
        pw = st.text_input("アクセスパスワード", type="password")
        submitted = st.form_submit_button("ログイン", type="primary")
        if submitted:
            if verify_password(pw, expected_plain=expected_plain, expected_sha256=expected_sha256):
                st.session_state["authenticated"] = True
                st.session_state["auth_user"] = "authorized_user"
                st.rerun()
            else:
                st.error("パスワードが正しくありません。")
    st.stop()
