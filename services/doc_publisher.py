"""経路B：GAS Web App 経由のGoogle Docs自動生成パブリッシャー（Python標準ライブラリのみ使用）."""

from __future__ import annotations

import json
import re
import socket
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

import streamlit as st

from config import DEFAULT_REPORT_ARCHIVE_FOLDER_ID, today_jst_str

_PERSONA_SHORT_CODES: Dict[str, str] = {
    "BANK_MANAGER": "BM",
    "INVESTOR": "INV",
    "HYBRID": "HYB",
}

_FORBIDDEN_TITLE_CHARS_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_MULTI_SPACE_RE = re.compile(r"[\s\u3000]+")


def _get_publisher_secrets() -> Dict[str, str]:
    """st.secrets['publisher'] を安全に読み取る（未設定・テスト環境でも例外を出さない）."""
    try:
        sec = st.secrets.get("publisher", {})
        if not sec:
            return {}
        return {
            "gas_webapp_url": str(sec.get("gas_webapp_url", "") or "").strip(),
            "token": str(sec.get("token", "") or "").strip(),
            "folder_id": str(sec.get("folder_id", "") or "").strip(),
        }
    except Exception:
        return {}


def is_doc_publisher_configured() -> bool:
    """経路B（GAS Web App）の接続URLおよびトークンが有効に設定されているかを返す."""
    sec = _get_publisher_secrets()
    url = sec.get("gas_webapp_url", "")
    token = sec.get("token", "")
    return bool(url.startswith("https://") and token)


def build_standard_doc_title(
    as_of_date: str,
    cat_id: str,
    persona: str,
    report_title: str,
    revision_no: int,
) -> str:
    """標準命名規則 `YYYYMMDD_<cat_id>_<視点略号>_<タイトル>_Rev<N>` を生成する（禁則文字サニタイズ付）."""
    date_digits = re.sub(r"[^0-9]", "", str(as_of_date or ""))
    if len(date_digits) >= 8:
        ymd = date_digits[:8]
    else:
        ymd = today_jst_str().replace("-", "")

    clean_cat = _FORBIDDEN_TITLE_CHARS_RE.sub("", str(cat_id or "").strip())
    clean_cat = _MULTI_SPACE_RE.sub("", clean_cat) or "GEN"

    p_code = _PERSONA_SHORT_CODES.get(str(persona or "").strip().upper(), "HYB")

    raw_title = str(report_title or "").strip()
    clean_title = _FORBIDDEN_TITLE_CHARS_RE.sub("_", raw_title)
    clean_title = _MULTI_SPACE_RE.sub("_", clean_title).strip("_")
    clean_title = re.sub(r"_+", "_", clean_title)
    if len(clean_title) > 60:
        clean_title = clean_title[:60].rstrip("_")
    if not clean_title:
        clean_title = "ResearchReport"

    try:
        rev_num = max(1, int(revision_no))
    except (TypeError, ValueError):
        rev_num = 1

    return f"{ymd}_{clean_cat}_{p_code}_{clean_title}_Rev{rev_num}"


def publish_report_to_google_doc(
    doc_title: str,
    meta_header: Dict[str, Any],
    markdown_body: str,
    report_id: str,
    folder_id: Optional[str] = None,
    timeout: int = 45,
) -> Tuple[bool, str, Dict[str, Any]]:
    """Python標準 urllib.request で GAS Web App へ HTTPS POST し、Google Doc を自動生成する.

    リダイレクト・タイムアウト・403・JSON異常をすべて安全に捕捉し、
    失敗時は `(False, error_msg, {})` を返してUI側の経路A手動登録へのフォールバックを可能にする。
    """
    sec = _get_publisher_secrets()
    url = sec.get("gas_webapp_url", "")
    token = sec.get("token", "")
    if not (url.startswith("https://") and token):
        return (
            False,
            "経路B（GAS Web App）が未設定です。`.streamlit/secrets.toml` の `[publisher]` を設定するか、経路A（URL手動指定で台帳保存）をご利用ください。",
            {},
        )

    target_folder_id = (
        str(folder_id or "").strip()
        or sec.get("folder_id", "")
        or DEFAULT_REPORT_ARCHIVE_FOLDER_ID
    )

    payload = {
        "token": token,
        "action": "publish_report_doc",
        "doc_title": str(doc_title or "").strip(),
        "meta_header": meta_header or {},
        "markdown_body": str(markdown_body or ""),
        "report_id": str(report_id or "").strip(),
        "folder_id": target_folder_id,
    }
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(
        url=url,
        data=body_bytes,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "ResearchPromptHub/2.2.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", 200)
            raw_body = resp.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return (
                False,
                f"GAS Web App 認証・権限エラー（HTTP {exc.code}）。トークン設定またはWebアプリのアクセス権限を確認してください（経路Aで手動保存可能です）。",
                {},
            )
        return (
            False,
            f"GAS Web App HTTPエラー（HTTP {exc.code}: {exc.reason}）。経路Aで手動保存してください。",
            {},
        )
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return (
                False,
                f"GAS Web App への接続がタイムアウトしました（{timeout}秒）。経路Aで手動保存してください。",
                {},
            )
        return (
            False,
            f"GAS Web App への接続に失敗しました（{reason}）。経路Aで手動保存してください。",
            {},
        )
    except (socket.timeout, TimeoutError):
        return (
            False,
            f"GAS Web App 応答がタイムアウトしました（{timeout}秒）。経路Aで手動保存してください。",
            {},
        )
    except Exception as exc:
        return (
            False,
            f"Google Docs自動生成中に予期せぬエラーが発生しました: {exc}（経路Aで手動保存可能です）。",
            {},
        )

    if status_code >= 400:
        return (
            False,
            f"GAS Web App が異常ステータス（HTTP {status_code}）を返しました。経路Aで手動保存してください。",
            {},
        )

    if not raw_body:
        return (
            False,
            "GAS Web App から空のレスポンスが返りました。経路Aで手動保存してください。",
            {},
        )

    if raw_body.lstrip().startswith("<"):
        return (
            False,
            "GAS Web App がJSONではなくHTMLを返しました（Googleログイン画面へのリダイレクトまたはデプロイ権限設定ミス）。経路Aで手動保存してください。",
            {},
        )

    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        return (
            False,
            f"GAS Web App の応答JSONを解析できませんでした（{exc.msg}）。経路Aで手動保存してください。",
            {},
        )

    if not isinstance(data, dict):
        return (
            False,
            "GAS Web App の応答形式が不正です（JSONオブジェクトではありません）。経路Aで手動保存してください。",
            {},
        )

    is_ok = bool(data.get("ok")) or str(data.get("status", "")).upper() == "OK"
    doc_url = str(data.get("doc_url") or data.get("url") or "").strip()
    if not is_ok:
        err_detail = str(data.get("error") or data.get("message") or "詳細不明のエラー")
        return (
            False,
            f"GAS Web App 側でエラーが返されました: {err_detail}（経路Aで手動保存可能です）。",
            {},
        )

    if not doc_url:
        return (
            False,
            "GAS Web App は成功を返しましたが、作成された Google Doc URL が含まれていません。",
            {},
        )

    result_data = dict(data)
    result_data["doc_url"] = doc_url
    msg = str(data.get("message") or f"Google Doc を作成しました: {doc_title}")
    return True, msg, result_data
