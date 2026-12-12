"""AI向けメタ指令書（調査プロンプト生成指示）エンジン — 完全API消費ゼロ・決定論合成."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

import pandas as pd

from config import (
    ACCESS_TIER_META,
    ALERT_DIRECTION_LABELS,
    ALL_REAL_NOTEBOOKS,
    DEPTH_OPTIONS,
    LIMITS,
    META_MODE_OPTIONS,
    ORIGIN_TYPE_LABELS,
    PERSONA_OPTIONS,
    TARGET_ENV_OPTIONS,
    normalize_notebook_name,
    parse_csv_tokens,
    safe_int,
    to_bool,
    today_jst_str,
)
from services.asset_parser import ASSET_BLOCK_MARKER, ASSET_OUTPUT_INSTRUCTION_BLOCK
from services.db_router import (
    _extract_tokens,
    _parse_date_safe,
    extract_region_tokens,
    get_macro_db_ids,
    lookup_region_meta,
)

# 日本語句読点・括弧を巻き込まない厳密URL抽出正規表現（v1.0.1是正継承）
URL_EXTRACT_PATTERN = re.compile(
    r"https?://[^\s<>\"'`\u3000、。，．・！？「」『』（）【】［］〔〕〈〉《》]+"
)

_REAL_NB_SET = set(ALL_REAL_NOTEBOOKS)


def extract_clean_urls(text: str) -> List[str]:
    """テキストから日本語句読点や括弧を巻き込まずに確定URLのみ抽出する."""
    seen = set()
    out: List[str] = []
    for m in URL_EXTRACT_PATTERN.findall(str(text or "")):
        u = m.rstrip(".,;:)")
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def is_google_news_redirect(url: str) -> bool:
    """Googleニュースの暗号化リダイレクトURLかどうかを判定する（A-1）."""
    return "news.google.com/rss/articles/" in str(url or "")


def estimate_tokens_ja(text: str) -> int:
    """日本語混在テキストの概算トークン数を算出する（安全側の目安: 1文字≒0.75トークン）."""
    return max(1, int(len(str(text or "")) * 0.75))


def _truncate(text: str, max_len: int) -> str:
    s = str(text or "").strip().replace("\n", " ")
    if len(s) <= max_len:
        return s
    return s[: max(0, max_len - 1)] + "…"


def _render_tpl_text(raw: Any, bdate: str) -> str:
    """テンプレート文字列内の {{base_date}} 等を安全置換する."""
    return str(raw or "").replace("{{base_date}}", bdate)


def _find_template_row(
    templates_df: Optional[pd.DataFrame],
    target_tool: str,
    persona: str,
) -> Dict[str, Any]:
    """04_Prompt_Templates から対象種別・視点に最も一致する行を取得する."""
    if templates_df is None or templates_df.empty:
        return {}
    df = templates_df.copy()
    if "is_active" in df.columns:
        df = df[df["is_active"].apply(to_bool)]
    sub = df[df["target_tool"].astype(str).str.upper() == target_tool.upper()]
    if sub.empty:
        return {}
    exact = sub[sub["persona"].astype(str).str.upper() == persona.upper()]
    if not exact.empty:
        return exact.iloc[0].to_dict()
    common = sub[sub["persona"].astype(str).str.upper() == "COMMON"]
    if not common.empty:
        return common.iloc[0].to_dict()
    return sub.iloc[0].to_dict()


def get_guardrail_rows(templates_df: Optional[pd.DataFrame]) -> List[Dict[str, Any]]:
    """04_Prompt_Templates の target_tool == GUARDRAIL_BLOCK 行一覧を返す."""
    if templates_df is None or templates_df.empty:
        return []
    df = templates_df.copy()
    if "is_active" in df.columns:
        df = df[df["is_active"].apply(to_bool)]
    sub = df[df["target_tool"].astype(str).str.upper() == "GUARDRAIL_BLOCK"]
    return [row.to_dict() for _, row in sub.iterrows()]


def get_policy_text(templates_df: Optional[pd.DataFrame], template_id: str, fallback: str) -> str:
    """04_Prompt_Templates の SOURCE_POLICY ブロック本文を取得する."""
    if templates_df is not None and not templates_df.empty:
        sub = templates_df[templates_df["template_id"].astype(str) == template_id]
        if not sub.empty:
            body = str(sub.iloc[0].get("role_instruction", "")).strip()
            if body:
                return body
    return fallback


def _format_doc_line(doc: Dict[str, Any], compact: bool) -> str:
    tier = str(doc.get("access_tier", "NOTEBOOK_READY"))
    badge = ACCESS_TIER_META.get(tier, {}).get("badge", f"[{tier}]")
    db_id = str(doc.get("db_id", ""))
    title = _truncate(str(doc.get("title", "")), 90 if compact else 180)
    pub = str(doc.get("published_date", "") or "日付未記載")
    nb = normalize_notebook_name(str(doc.get("notebook_name", "")))
    is_real_nb = bool(nb and nb in _REAL_NB_SET)
    src_url = str(doc.get("source_url", "")).strip()
    note = _truncate(str(doc.get("key_metrics_note", "")), 90 if compact else 220)

    if compact:
        if tier == "WEB_URL_FALLBACK" and src_url:
            tail = f" | URL: {src_url}"
        elif nb:
            tail = f" | NB: {nb}" if is_real_nb else f" | DB直結: {nb}"
        else:
            tail = ""
        return f"- {badge}[{db_id}] {title} ({pub}){tail}"

    parts = [f"- {badge}[{db_id}] **{title}**（公表: {pub}）"]
    if nb:
        if is_real_nb:
            parts.append(f"  - NotebookLM: `{nb}`")
        else:
            parts.append(f"  - DB直結ソース（Notebook外）: `{nb}`")
    if note:
        parts.append(f"  - 要点/指標: {note}")
    if tier == "WEB_URL_FALLBACK" and src_url:
        parts.append(f"  - 原資料確定URL: {src_url}")
    elif doc.get("drive_url"):
        parts.append(f"  - Drive URL: {doc['drive_url']}")
    pit = str(doc.get("pitfall_or_anchor_note", "")).strip()
    if pit:
        parts.append(f"  - 解釈注意/アンカー: {_truncate(pit, 180)}")
    return "\n".join(parts)


def plan_notebook_relay_phases(
    notebooks: List[str], max_per_turn: int = LIMITS["MAX_NOTEBOOKS_PER_TURN"]
) -> List[List[str]]:
    """選択されたNotebook一覧を1ターン最大 max_per_turn 冊ずつの精読フェーズへ分割する."""
    cleaned: List[str] = []
    for nb in notebooks or []:
        norm = normalize_notebook_name(nb)
        if norm and norm not in cleaned:
            cleaned.append(norm)
    step = max(1, int(max_per_turn))
    return [cleaned[i : i + step] for i in range(0, len(cleaned), step)]


def collect_tier3_preload_urls(
    selected_docs: List[Dict[str, Any]],
    basket_signals: List[Dict[str, Any]],
) -> Tuple[List[str], List[str]]:
    """Tier 3 未同期原資料URLと、Googleニュース暗号化URL一覧を分離抽出する."""
    tier3_urls: List[str] = []
    gnews_urls: List[str] = []

    for doc in selected_docs:
        if str(doc.get("access_tier", "")) == "WEB_URL_FALLBACK":
            for u in extract_clean_urls(str(doc.get("source_url", ""))):
                if u not in tier3_urls:
                    tier3_urls.append(u)

    for sig in basket_signals:
        for u in extract_clean_urls(str(sig.get("trigger_source_urls", ""))):
            if is_google_news_redirect(u):
                if u not in gnews_urls:
                    gnews_urls.append(u)
            elif u not in tier3_urls:
                tier3_urls.append(u)

    return tier3_urls, gnews_urls


def build_topic_selector_instruction(
    top_signals: List[Dict[str, Any]],
    persona: str,
    region_meta: Optional[Dict[str, Any]],
    templates_df: Optional[pd.DataFrame],
    base_date: Optional[str] = None,
) -> Dict[str, Any]:
    """種別A（テーマ未決定モード）: 『本日の調査テーマ選定・優先順位付け指令書』を生成する."""
    bdate = base_date or today_jst_str()
    tpl = _find_template_row(templates_df, "TOPIC_SELECTOR", persona)
    role_txt = _render_tpl_text(tpl.get("role_instruction", ""), bdate) or (
        f"あなたは私の専属リサーチ・ディレクターです。調査基準日（{bdate}）時点で、"
        "下記アプリ検知シグナル群と直近48時間のWeb世間トレンドを突合し、今調べるべき調査テーマを5案提案してください。"
    )
    scope_txt = _render_tpl_text(tpl.get("research_scope_block", ""), bdate) or (
        "1) 下記アプリ検知の上位シグナル群を土台とする。\n"
        "2) Web検索で直近48時間の経済・国際・金融・拡張6領域のトップ話題を補完する。\n"
        "3) ①世間の最重要トレンド、②保有DB・統計異常から見える独自論点、③見落としがちな死角・逆張りリスクの3象限から計5案を選定する。"
    )
    out_fmt = _render_tpl_text(tpl.get("output_sections_md", ""), bdate) or (
        "## 提案フォーマット（全5案）\n"
        "各案ごとに【象限】【重要度★】【テーマ案】【今押さえるべき理由】【活用できる保有DB・統計】【実務・投資への効用】を示し、"
        "末尾でユーザーへ選択を求めてから、選んだ案の調査プロンプト設計（壁打ち）へ進んでください。"
    )

    region_line = "全国（特定地域絞り込みなし）"
    if region_meta and region_meta.get("region_l2_pref") not in (None, "", "全国"):
        region_line = (
            f"{region_meta.get('region_l1_area', '')} / {region_meta.get('region_l2_pref', '')} / "
            f"{region_meta.get('region_l3_district', '')} "
            f"（主要産業: {region_meta.get('key_industries', '')}）"
        )

    signal_lines: List[str] = []
    has_gnews = False
    for idx, sig in enumerate(top_signals[: LIMITS["TOPIC_SELECTOR_TOP_N"]], start=1):
        origin_lbl = ORIGIN_TYPE_LABELS.get(str(sig.get("origin_type", "")), str(sig.get("origin_type", "")))
        dir_lbl = ALERT_DIRECTION_LABELS.get(str(sig.get("alert_direction", "NEUTRAL")), "")
        score = safe_int(sig.get("total_score_100"), safe_int(sig.get("priority_score"), 3) * 18)
        gap_tag = " 【⚡逆張りギャップ】" if to_bool(sig.get("is_gap_alert", False)) else ""
        watch_tag = f" 【🔔個人監視一致:{sig.get('matched_watch_history_id')}】" if str(sig.get("matched_watch_history_id", "")).strip() else ""
        urls = extract_clean_urls(str(sig.get("trigger_source_urls", "")))
        if any(is_google_news_redirect(u) for u in urls):
            has_gnews = True
        signal_lines.append(
            f"{idx}. **[{score}点 / {origin_lbl} {dir_lbl}]**{gap_tag}{watch_tag} "
            f"{_truncate(str(sig.get('title', '')), 95)}\n"
            f"   - 分類: {sig.get('category_l1', '')} > {sig.get('category_l2', '')} | 地域: {sig.get('region_scope', '全国')}\n"
            f"   - 要点: {_truncate(str(sig.get('summary', '')), 140)}\n"
            f"   - 理由: {_truncate(str(sig.get('why_now', '')), 120)}"
        )

    if not signal_lines:
        signal_lines.append("- （本日の検知シグナルが0件のため、Web直近48時間の経済・国際・金融・拡張6領域の重要トピックから5案を提案してください）")

    gnews_note = (
        "\n> ※ Googleニュース経由の見出しはリダイレクトURLを含むため、必要に応じて見出しタイトルから一次報道・公式発表を直接検索確認してください。"
        if has_gnews
        else ""
    )

    prompt = f"""# AI向け：本日の調査テーマ選定・優先順位付け指令書（種別A）

## 1. 役割と目的（調査基準日：{bdate}）
{role_txt}

- **対象視点**：{PERSONA_OPTIONS.get(persona, persona)}
- **対象地域**：{region_line}

## 2. テーマ選定ルール（保有DB × 世間トレンド突合）
{scope_txt}

## 3. アプリ検知・本日の上位シグナル群（4軸重要度スコア降順）
{chr(10).join(signal_lines)}{gnews_note}

## 4. 出力形式と次ステップへの遷移
{out_fmt}

## 5. 必須ガードレール
- 推測URLの生成・未確認数値の創作を厳禁とし、一次情報（公的機関・保有DB・企業IR・主要経済紙）を優先すること。
- 私が1案（または複数案の組み合わせ）を選定したら、そのまま「保有DBを最大限に活用した調査レポート用プロンプト」の壁打ち設計へ移行すること。
"""
    prompt = prompt.strip()
    return {
        "prompt": prompt,
        "char_count": len(prompt),
        "est_tokens": estimate_tokens_ja(prompt),
        "output_kind": "TOPIC_SELECTOR",
        "preload_urls": [],
    }


def build_six_layer_meta_instruction(
    *,
    persona: str,
    depth_level: str,
    target_tool: str,
    meta_mode: str,
    verbosity: str,
    category_l1: str,
    category_l2: str,
    angle: str,
    theme_title: str,
    user_memo: str,
    basket_signals: List[Dict[str, Any]],
    region_meta: Optional[Dict[str, Any]],
    include_region_details: bool,
    priority_notebooks: List[str],
    layer1_docs: List[Dict[str, Any]],
    layer2_docs: List[Dict[str, Any]],
    layer3_docs: List[Dict[str, Any]],
    macro_series: List[Dict[str, Any]],
    counterpart_series_ids: List[str],
    pitfall_notes: List[str],
    selected_guardrail_ids: List[str],
    templates_df: Optional[pd.DataFrame],
    base_date: Optional[str] = None,
    diff_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """種別B（6層メタ指令書）および定点観測差分メタ指令書を決定論合成する（API消費ゼロ）."""
    bdate = base_date or today_jst_str()
    compact = verbosity == "STANDARD"
    tpl = _find_template_row(templates_df, meta_mode, persona)

    role_txt = _render_tpl_text(tpl.get("role_instruction", ""), bdate) or (
        f"あなたは私の専属リサーチ・ディレクターです。調査基準日（{bdate}）のもと、"
        "以下の検知シグナルと保有DB3層スコープを最大限に活用し、最高精度の調査レポートを得るための"
        "『調査レポート用プロンプト』を設計してください。"
    )
    progress_txt = _render_tpl_text(tpl.get("research_scope_block", ""), bdate) or (
        "いきなり最終プロンプトを確定せず、まず重点仮説（3〜5案）と3層スコープ内の優先資料選定を逆提案し、"
        "承認後に完成版調査プロンプトを出力してください。"
        if meta_mode == "META_DIALOGUE"
        else "対話ステップを省略し、参照ソース選定理由・完成版調査プロンプト・自己監査結果を1回で出力してください。"
    )
    sections_txt = _render_tpl_text(tpl.get("output_sections_md", ""), bdate)
    fallback_url_rule = _render_tpl_text(tpl.get("fallback_url_rule", ""), bdate) or (
        "Tier 3（未同期）の確定URLへ直接アクセスして一次確認すること。"
        "HTTP 403等で閲覧不可の場合は推測補完せず『閲覧不可』と明記し、発行機関公式ページ検索で代替確認せよ。"
    )

    source_policy_txt = get_policy_text(
        templates_df,
        "POL_SOURCE_STD",
        "①保有6大DBの一次資料・統計 ＞ ②官公庁・中銀・IR公式 ＞ ③専門調査機関・主要経済紙の優先階層を厳守し、"
        "DB公表日までは内部DBを正本、以降〜基準日の空白期間のみWeb一次情報で補完させること。",
    )
    relay_policy_txt = get_policy_text(
        templates_df,
        "POL_RELAY_3PHASE",
        "Phase 1（国内実体・コアDB精読・NB最大3冊）→ Phase 2（海外・市場・対照統計クロス検証）→ "
        "Phase 3（全ファクト統合＆レッドチーム反証レポート化）の3段階連続プロンプト群を設計すること。",
    )

    all_docs = layer1_docs + layer2_docs + layer3_docs
    tier3_urls, gnews_urls = collect_tier3_preload_urls(all_docs, basket_signals)
    max_nb_per_turn = LIMITS.get("MAX_NOTEBOOKS_PER_TURN", 3)
    norm_notebooks = [nb for chunk in plan_notebook_relay_phases(priority_notebooks, max_nb_per_turn) for nb in chunk]
    nb_phases = plan_notebook_relay_phases(norm_notebooks, max_nb_per_turn)
    nb_relay_active = len(norm_notebooks) > max_nb_per_turn
    need_relay = (
        nb_relay_active
        or target_tool == "STEPWISE_3STAGE"
        or depth_level == "LV4"
        or len(all_docs) >= 12
    )

    # 司令2: 地域コンテキスト整形
    region_block = "- **対象地域**：全国（特定地域の絞り込みなし）"
    if region_meta and region_meta.get("region_l2_pref") not in (None, "", "全国"):
        r_path = f"{region_meta.get('region_l1_area', '')} / {region_meta.get('region_l2_pref', '')} / {region_meta.get('region_l3_district', '')}"
        lines = [f"- **対象地域**：{r_path}"]
        if include_region_details:
            if region_meta.get("major_cities"):
                lines.append(f"  - 主要自治体・経済圏: {region_meta['major_cities']}")
            if region_meta.get("key_industries"):
                lines.append(f"  - 主要産業: {region_meta['key_industries']}")
            if region_meta.get("regional_stat_keywords"):
                lines.append(f"  - 地域統計・参照機関: {region_meta['regional_stat_keywords']}")
        region_block = "\n".join(lines)

    # 司令2: バスケット選択シグナル整形
    sig_lines: List[str] = []
    for i, sig in enumerate(basket_signals, start=1):
        origin_lbl = ORIGIN_TYPE_LABELS.get(str(sig.get("origin_type", "")), str(sig.get("origin_type", "")))
        gap_s = " [逆張りギャップ]" if to_bool(sig.get("is_gap_alert", False)) else ""
        sig_lines.append(
            f"{i}. [{origin_lbl}{gap_s}] {_truncate(str(sig.get('title', '')), 100)}\n"
            f"   - 要点: {_truncate(str(sig.get('summary', '')), 140 if compact else 320)}\n"
            f"   - 検知理由: {_truncate(str(sig.get('why_now', '')), 120 if compact else 240)}"
        )
    basket_block = "\n".join(sig_lines) if sig_lines else "- （特定シグナル未選択：下記テーマ設定から直接調査プロンプトを設計）"

    # 司令3: 3層スコープ＆マクロ統計＆ディクショナリ注意点整形
    nb_line = ", ".join(f"`{nb}`" for nb in norm_notebooks) if norm_notebooks else "（対象カテゴリーに応じて保有24冊から選定）"
    if nb_relay_active:
        nb_label = (
            f"参照対象NotebookLM（全{len(norm_notebooks)}冊・キャップ解除／"
            f"自動分割精読リレー：1ターン最大{max_nb_per_turn}冊×{len(nb_phases)}フェーズ＋最終統合）"
        )
    elif norm_notebooks:
        nb_label = f"参照対象NotebookLM（全{len(norm_notebooks)}冊／単一ターン精読可）"
    else:
        nb_label = "参照対象NotebookLM（保有24冊から選定）"
    l1_lines = [_format_doc_line(d, compact=compact) for d in layer1_docs] or ["- （自動該当なし：優先Notebookおよび下記統計をコア根拠とせよ）"]
    l2_lines = [_format_doc_line(d, compact=compact) for d in layer2_docs] or ["- （隣接領域のクロス検証資料はAI側で保有DB・公的一次情報から補完提案せよ）"]
    l3_lines = [_format_doc_line(d, compact=compact) for d in layer3_docs] or ["- （対照・反証視点は下記対照系列およびレッドチーミング規則に基づき設計せよ）"]

    macro_lines: List[str] = []
    for m in macro_series:
        code = str(m.get("doc_or_series_id", "")).strip()
        m_title = _truncate(str(m.get("title", "")), 55)
        m_note = _truncate(str(m.get("key_metrics_note", "")), 85 if compact else 180)
        macro_lines.append(f"- `{code}` {m_title}（{m.get('published_date', '')}）: {m_note}")
    macro_block = "\n".join(macro_lines) if macro_lines else "- （カテゴリー既定の主要マクロ統計系列を参照）"

    cp_block = ", ".join(f"`{c}`" for c in counterpart_series_ids) if counterpart_series_ids else "なし"
    pitfall_lines = [f"- {_truncate(p, 120 if compact else 320)}" for p in pitfall_notes]
    pitfall_block = "\n".join(pitfall_lines) if pitfall_lines else "- （速報改定バイアス・季節調整・基準年差に留意させること）"

    # Tier 3 & Googleニュース URL 処理ブロック
    tier3_section = ""
    if tier3_urls:
        if target_tool == "NOTEBOOK_LM":
            tier3_section = (
                "\n#### 【NotebookLM実行時の未同期URL取扱】\n"
                "- NotebookLMは未登録URLを自律ブラウズできないため、別枠出力された「事前投入URLリスト」をソース追加後に実行する前提でプロンプトを設計すること。"
            )
        else:
            url_bullets = "\n".join(f"  - {u}" for u in tier3_urls[:10])
            tier3_section = f"\n#### 【Tier 3 未同期・原資料確定URL（直接確認対象）】\n{fallback_url_rule}\n{url_bullets}"

    gnews_section = ""
    if gnews_urls:
        gnews_section = (
            "\n#### 【Googleニュース経由記事の一次確認注釈（A-1）】\n"
            "- 選択シグナルに `news.google.com/rss/articles/...` 形式の暗号化URLが含まれるため、"
            "AIが作成するプロンプト内では「URLの直接読込に依存せず、見出しタイトルから一次報道・公式発表を直接検索確認せよ」と明記すること。"
        )

    # 司令6: 選択済みガードレール展開
    gr_map = {str(g.get("template_id", "")): g for g in get_guardrail_rows(templates_df)}
    gr_lines: List[str] = []
    for gid in selected_guardrail_ids:
        g = gr_map.get(gid)
        if g:
            gr_lines.append(f"- **{g.get('template_name', gid)}**：{_truncate(str(g.get('role_instruction', '')), 220 if compact else 500)}")
    if not gr_lines:
        gr_lines.append("- **推測URL禁止＆出典インライン明記**：未確認URL・数値の創作を厳禁とし、全重要数値へ出典と統計IDを明記させること。")
        gr_lines.append("- **AIプロンプト自己監査ゲート**：出力前に①保有DB未活用領域の有無、②特定結論への誘導バイアス有無、③地域・産業・定量粒度の十分性を自己点検・修正してから提示すること。")

    # 定点観測差分コンテキスト（タブ3から起動時）
    diff_section = ""
    title_prefix = "AI向け：調査レポート用プロンプト生成指示（6層メタ指令書）"
    output_kind = meta_mode
    if diff_context:
        title_prefix = "AI向け：定点観測・差分検証プロンプト生成指示（6層メタ指令書）"
        output_kind = "DIFF_MONITOR"
        since_d = diff_context.get("since_date", "前回調査日")
        parent_id = diff_context.get("parent_history_id", "")
        prev_title = diff_context.get("parent_theme_title", "")
        diff_section = (
            f"\n## 【定点観測・差分調査モード指定】\n"
            f"- **前回調査**：`{parent_id}`（基準日：{since_d} / 件名：{prev_title}）\n"
            f"- **設計指示**：ゼロから一般論を書き直さず、**前回基準日（{since_d}）以降に発生した新規統計異常・新着一次資料・前提崩壊の変化点**に焦点を当てた「差分アップデート調査プロンプト」を設計すること。\n"
        )

    relay_block = ""
    if need_relay:
        if nb_relay_active:
            phase_lines = [
                f"- **Phase {idx}（NotebookLM {len(chunk)}冊精読）**：" + ", ".join(f"`{nb}`" for nb in chunk)
                for idx, chunk in enumerate(nb_phases, start=1)
            ]
            final_phase_no = len(nb_phases) + 1
            phase_lines.append(
                f"- **Phase {final_phase_no}（全フェーズ統合・矛盾照合＆レッドチーム反証）**："
                f"Phase 1〜{len(nb_phases)} で抽出した全ファクト・統計値・引用出典を統合し、DB間の見解差異と反証リスクを検証した最終レポートを生成する。"
            )
            relay_block = (
                f"\n### 分割精読 → 統合合成リレー自動指定（参照Notebook {len(norm_notebooks)}冊 ＞ 1ターン上限{max_nb_per_turn}冊）\n"
                f"- 1ターンで4冊以上のNotebookLMを同時参照すると精読精度の低下やタイムアウトを招くため、"
                f"以下の**{final_phase_no}段階連続リレー用プロンプト群**（各ターン最大{max_nb_per_turn}冊）を順番に実行できる形式で設計すること。\n"
                f"{chr(10).join(phase_lines)}\n"
                f"- 共通リレー方針：{relay_policy_txt}\n"
            )
        else:
            relay_block = f"\n### 分割精読 → 統合合成リレー指定\n{relay_policy_txt}\n"

    prompt = f"""# {title_prefix}

## 司令1：AIの役割と進行モード（調査基準日：{bdate}）
{role_txt}

- **進行モード**：{META_MODE_OPTIONS.get(meta_mode, meta_mode)}
- **想定実行環境**：{TARGET_ENV_OPTIONS.get(target_tool, target_tool)}
- **進行手順**：{progress_txt}
{diff_section}
## 司令2：調査対象・バスケット選択シグナル・地域コンテキスト
- **調査テーマ件名**：{theme_title or f'{category_l2}（{angle}）'}
- **カテゴリー**：{category_l1} ＞ {category_l2}
- **主な切り口**：{angle or '総合分析'}
- **対象視点**：{PERSONA_OPTIONS.get(persona, persona)}
- **分析深度**：{DEPTH_OPTIONS.get(depth_level, depth_level)}
{region_block}
- **ユーザー補足メモ・検証したい仮説**：{user_memo.strip() or '（特記なし。シグナルと保有DBから重要仮説を逆提案せよ）'}

### 選択シグナル群（掛け合わせ対象）
{basket_block}

## 司令3：保有データベース最大活用ディレクティブ（3層スコープ＆3段階ティア）
- **{nb_label}**：{nb_line}
- **Layer 1（コア根拠：結論の土台となる一次資料）**：
{chr(10).join(l1_lines)}
- **Layer 2（広域クロス検証：隣接カテゴリー・他DB・サプライチェーン連想）**：
{chr(10).join(l2_lines)}
- **Layer 3（対照・反証枠：逆指標・衝突シグナル・バイアス排除）**：
{chr(10).join(l3_lines)}
- **参照すべきマクロ統計系列**：
{macro_block}
- **統計ディクショナリ対照確認推奨系列**：{cp_block}
- **統計解釈上の落とし穴・改定バイアス注意点**：
{pitfall_block}{tier3_section}{gnews_section}

## 司令4：適格な参照記事・一次情報の選定基準（正確性担保）
{source_policy_txt}

## 司令5：調査深度・実行環境別の出力構成要件
{sections_txt or '結論サマリー・定量エビデンス・現場/市場波及・実務アクション・リスク反証・定点観測KPIを必須章立てとして組み込むこと。'}
{relay_block}
## 司令6：品質ガードレール ＆ AIプロンプト自己監査（セルフレビュー）
作成する調査プロンプトに以下を必ず組み込み、提示前に自己監査を完了すること：
{chr(10).join(gr_lines)}

{ASSET_OUTPUT_INSTRUCTION_BLOCK}
"""
    prompt = prompt.strip()
    char_count = len(prompt)
    est_tokens = estimate_tokens_ja(prompt)
    return {
        "prompt": prompt,
        "char_count": char_count,
        "est_tokens": est_tokens,
        "recommend_relay": char_count > LIMITS["COMPACT_TARGET_MAX_CHARS"],
        "notebook_count": len(norm_notebooks),
        "notebook_relay_active": nb_relay_active,
        "notebook_relay_phases": nb_phases,
        "preload_urls": tier3_urls,
        "gnews_urls": gnews_urls,
        "output_kind": output_kind,
    }


# ==============================================================================
# v2.2.0: 資産リバイス用 新着ソース抽出 ＆ 5層リバイス＆差分比較指令書エンジン
# ==============================================================================


def _parse_prev_used_source_sets(prev_used_sources: Optional[Any]) -> Tuple[Set[str], Set[str], Set[str]]:
    """prev_used_sources（dict / JSON文字列 / list）から使用済みID・コード・タイトル集合を抽出する."""
    used_sids: Set[str] = set()
    used_codes: Set[str] = set()
    used_titles: Set[str] = set()

    if not prev_used_sources:
        return used_sids, used_codes, used_titles

    obj = prev_used_sources
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except Exception:
            for tok in parse_csv_tokens(obj):
                used_sids.add(tok)
                used_codes.add(tok.upper())
            return used_sids, used_codes, used_titles

    def _collect_item(item: Any) -> None:
        if isinstance(item, str):
            s = item.strip()
            if s:
                used_sids.add(s)
                used_codes.add(s.upper())
                used_titles.add(s.lower())
        elif isinstance(item, dict):
            for k in ("snapshot_id", "id", "doc_id"):
                v = str(item.get(k, "") or "").strip()
                if v:
                    used_sids.add(v)
            for k in ("doc_or_series_id", "series_id", "code"):
                v = str(item.get(k, "") or "").strip()
                if v:
                    used_codes.add(v.upper())
            t = str(item.get("title", "") or "").strip()
            if t:
                used_titles.add(t.lower())

    if isinstance(obj, dict):
        for k in ("doc_ids", "layer1_ids", "layer2_ids", "layer3_ids", "snapshot_ids", "docs"):
            vals = obj.get(k) or []
            if isinstance(vals, list):
                for v in vals:
                    _collect_item(v)
        for k in ("macro_ids", "series_ids", "macros"):
            vals = obj.get(k) or []
            if isinstance(vals, list):
                for v in vals:
                    _collect_item(v)
    elif isinstance(obj, list):
        for v in obj:
            _collect_item(v)

    return used_sids, used_codes, used_titles


def extract_new_sources_since(
    hub_data: Dict[str, pd.DataFrame],
    category_l1: str,
    category_l2: str,
    region_path: str,
    prev_as_of_date: str,
    prev_used_sources: Optional[Dict[str, Any]] = None,
) -> Dict[str, pd.DataFrame]:
    """02_DB_Index_Snapshot から該当カテゴリー・地域の資料・統計を抽出し、新着・前回使用済フラグを付与して返す."""
    snapshot_df = hub_data.get("snapshot", pd.DataFrame())
    categories_df = hub_data.get("categories", pd.DataFrame())
    registry_df = hub_data.get("registry", pd.DataFrame())
    regions_df = hub_data.get("regions", pd.DataFrame())

    base_cols = list(snapshot_df.columns) if (snapshot_df is not None and not snapshot_df.empty) else [
        "snapshot_id", "db_id", "source_sheet", "doc_or_series_id",
        "title", "category_tags", "region_tags", "published_date",
        "access_tier", "notebook_name", "drive_url", "source_url",
        "raw_sync_status", "key_metrics_note", "is_pinned_core", "synced_at",
        "counterpart_refs", "pitfall_or_anchor_note",
    ]
    extra_cols = ["is_new_since_prev", "was_used_prev", "_match_score"]

    if snapshot_df is None or snapshot_df.empty:
        empty_df = pd.DataFrame(columns=base_cols + extra_cols)
        return {"docs_df": empty_df.copy(), "macros_df": empty_df.copy()}

    macro_db_ids = get_macro_db_ids(registry_df if registry_df is not None else pd.DataFrame())
    prev_dt = _parse_date_safe(prev_as_of_date)
    used_sids, used_codes, used_titles = _parse_prev_used_source_sets(prev_used_sources)

    # カテゴリーマスタから優先DB・統計コード・ルーティング語を補完
    priority_dbs: Set[str] = set()
    priority_macro_codes: Set[str] = set()
    kw_tokens: List[str] = _extract_tokens(category_l1) + _extract_tokens(category_l2)

    if categories_df is not None and not categories_df.empty and category_l2:
        matched_cat = categories_df[categories_df["category_l2"].astype(str).str.strip() == str(category_l2).strip()]
        if not matched_cat.empty:
            crow = matched_cat.iloc[0]
            priority_dbs.update(parse_csv_tokens(crow.get("priority_db_ids")))
            priority_macro_codes.update(c.upper() for c in parse_csv_tokens(crow.get("priority_macro_codes")))
            kw_tokens.extend(parse_csv_tokens(crow.get("routing_keywords")))

    region_meta = lookup_region_meta(region_path, regions_df)
    region_tokens = [t.lower() for t in extract_region_tokens(region_meta)]
    kw_lower = list(dict.fromkeys(k.lower() for k in kw_tokens if len(k) >= 2))

    doc_rows: List[Dict[str, Any]] = []
    macro_rows: List[Dict[str, Any]] = []

    for _, row in snapshot_df.iterrows():
        rec = row.to_dict()
        sid = str(rec.get("snapshot_id", "") or "").strip()
        db_id = str(rec.get("db_id", "") or "").strip()
        if not sid or not db_id:
            continue

        code = str(rec.get("doc_or_series_id", "") or "").strip()
        code_upper = code.upper()
        title_str = str(rec.get("title", "") or "").strip()
        raw_pub = rec.get("published_date", "")
        pub_str = "" if pd.isna(raw_pub) else str(raw_pub).strip()
        pub_dt = _parse_date_safe(pub_str)

        is_new = bool(prev_dt and pub_dt and pub_dt > prev_dt)

        was_used = (
            sid in used_sids
            or (bool(code_upper) and code_upper in used_codes)
            or (bool(title_str) and title_str.lower() in used_titles)
        )

        hay = " ".join(
            str(rec.get(k, "") or "")
            for k in ("title", "category_tags", "region_tags", "source_sheet", "key_metrics_note")
        ).lower()

        score = 0
        if was_used:
            score += 35
        if is_new:
            score += 20
        if code_upper and code_upper in priority_macro_codes:
            score += 30
        if db_id in priority_dbs:
            score += 10
        kw_hits = sum(1 for kw in kw_lower[:25] if kw in hay)
        score += min(25, kw_hits * 5)
        reg_hits = sum(1 for rt in region_tokens[:15] if rt in hay)
        score += min(15, reg_hits * 5)

        # 関連性フィルタ（前回使用済・優先系列・キーワード/地域一致・新着×優先DB）
        is_relevant = (
            was_used
            or (code_upper in priority_macro_codes)
            or kw_hits > 0
            or reg_hits > 0
            or (is_new and db_id in priority_dbs)
            or (not kw_lower and not region_tokens)
        )
        if not is_relevant:
            continue

        rec["is_new_since_prev"] = bool(is_new)
        rec["was_used_prev"] = bool(was_used)
        rec["_match_score"] = int(score)

        if db_id in macro_db_ids:
            macro_rows.append(rec)
        else:
            doc_rows.append(rec)

    def _to_sorted_df(items: List[Dict[str, Any]]) -> pd.DataFrame:
        if not items:
            return pd.DataFrame(columns=base_cols + extra_cols)
        items.sort(
            key=lambda x: (
                1 if x.get("is_new_since_prev") else 0,
                1 if x.get("was_used_prev") else 0,
                int(x.get("_match_score", 0)),
                str(x.get("published_date", "")),
            ),
            reverse=True,
        )
        return pd.DataFrame(items)

    return {
        "docs_df": _to_sorted_df(doc_rows),
        "macros_df": _to_sorted_df(macro_rows),
    }


def build_asset_revise_prompt(
    asset_row: Dict[str, Any],
    new_base_date: str,
    new_persona: str,
    new_depth: str,
    new_region_path: str,
    new_target_tool: str,
    selected_docs_df: pd.DataFrame,
    selected_macros_df: pd.DataFrame,
    selected_notebooks: List[str],
    revision_notes: str = "",
) -> Dict[str, Any]:
    """既存レポート資産を最新データで改定・差分比較するための5層統合指令書を生成する."""
    bdate = str(new_base_date or "").strip() or today_jst_str()
    prev_report_id = str(asset_row.get("report_id", "") or "").strip()
    series_key = str(asset_row.get("series_key", "") or "").strip()
    source_history_id = str(asset_row.get("source_history_id", "") or "").strip()
    prev_rev = max(1, safe_int(asset_row.get("revision_no"), 1))
    next_rev = prev_rev + 1
    prev_as_of = str(asset_row.get("as_of_date", "") or "").strip()[:10] or "前回基準日不明"
    prev_title = str(asset_row.get("report_title", "") or "(無題)").strip()
    cat_l1 = str(asset_row.get("category_l1", "") or "").strip()
    cat_l2 = str(asset_row.get("category_l2", "") or "").strip()
    prev_doc_url = str(asset_row.get("report_doc_url", "") or "").strip()
    prev_summary = str(asset_row.get("executive_summary", "") or "").strip()
    prev_issues = str(asset_row.get("key_issues", "") or "").strip()
    prev_prompt = str(asset_row.get("final_prompt_text", "") or "").strip()

    # Notebook分割リレー計画
    max_nb_per_turn = LIMITS.get("MAX_NOTEBOOKS_PER_TURN", 3)
    nb_phases = plan_notebook_relay_phases(selected_notebooks or [], max_nb_per_turn)
    norm_notebooks = [nb for chunk in nb_phases for nb in chunk]
    nb_relay_active = len(norm_notebooks) > max_nb_per_turn

    # 選択資料整形＋Tier3 URL抽出
    doc_records = selected_docs_df.to_dict(orient="records") if (selected_docs_df is not None and not selected_docs_df.empty) else []
    macro_records = selected_macros_df.to_dict(orient="records") if (selected_macros_df is not None and not selected_macros_df.empty) else []
    tier3_urls, _ = collect_tier3_preload_urls(doc_records, [])

    doc_lines: List[str] = []
    for d in doc_records:
        badges: List[str] = []
        if to_bool(d.get("is_new_since_prev", False)):
            badges.append("🆕前回以降の新着")
        if to_bool(d.get("was_used_prev", False)):
            badges.append("📌前回使用済")
        prefix = f"[{' / '.join(badges)}] " if badges else ""
        base_line = _format_doc_line(d, compact=True)
        doc_lines.append(f"- {prefix}{base_line[2:]}" if base_line.startswith("- ") else f"- {prefix}{base_line}")
    if not doc_lines:
        doc_lines.append("- （選択資料なし：前回レポートの参照骨格と下記Notebook／最新一次情報から補完すること）")

    macro_lines: List[str] = []
    for m in macro_records:
        flags: List[str] = []
        if to_bool(m.get("is_new_since_prev", False)):
            flags.append("🆕新着")
        if to_bool(m.get("was_used_prev", False)):
            flags.append("📌前回使用済")
        flag_s = f"[{'/'.join(flags)}] " if flags else ""
        code = str(m.get("doc_or_series_id", "")).strip()
        m_title = _truncate(str(m.get("title", "")), 60)
        m_pub = str(m.get("published_date", "") or "")
        m_note = _truncate(str(m.get("key_metrics_note", "")), 100)
        macro_lines.append(f"- {flag_s}`{code}` {m_title}（{m_pub}）: {m_note}")
    if not macro_lines:
        macro_lines.append("- （選択統計系列なし：前回調査で参照した主要マクロ指標の最新値を必ず確認すること）")

    nb_line = ", ".join(f"`{nb}`" for nb in norm_notebooks) if norm_notebooks else "（対象カテゴリーに応じて保有24冊から選定）"
    relay_note = ""
    if nb_relay_active:
        phase_lines = [
            f"  - Phase {i}（{len(chunk)}冊）: " + ", ".join(f"`{nb}`" for nb in chunk)
            for i, chunk in enumerate(nb_phases, start=1)
        ]
        relay_note = (
            f"\n- **Notebook分割精読リレー指定**（全{len(norm_notebooks)}冊 ＞ 1ターン上限{max_nb_per_turn}冊）：\n"
            + "\n".join(phase_lines)
        )

    tier3_block = ""
    if tier3_urls:
        if new_target_tool == "NOTEBOOK_LM":
            tier3_block = (
                "\n- **Tier 3 未同期URL（NotebookLM事前ソース投入対象）**：\n"
                + "\n".join(f"  - {u}" for u in tier3_urls[:12])
            )
        else:
            tier3_block = (
                "\n- **Tier 3 未同期・原資料確定URL（直接一次確認対象・推測補完厳禁）**：\n"
                + "\n".join(f"  - {u}" for u in tier3_urls[:12])
            )

    # A-B4: 前回プロンプト内の最長連続バッククォート数+1（最小4連）の動的コードフェンス
    prev_prompt_body = (
        prev_prompt
        or "（前回最終プロンプト未登録：前回論点・要約と下記最新データパックから標準構造で改定設計すること）"
    )
    backtick_runs = re.findall(r"`+", prev_prompt_body)
    max_bt = max((len(r) for r in backtick_runs), default=0)
    prompt_fence = "`" * max(4, max_bt + 1)

    # S-4: 実値入りリバイス専用JSONテンプレート（汎用テンプレート連結を廃止）
    revise_json_sample = json.dumps(
        {
            "series_key": series_key,
            "parent_report_id": prev_report_id,
            "revision_no": next_rev,
            "source_history_id": source_history_id,
            "report_title": prev_title,
            "as_of_date": bdate,
            "category_l1": cat_l1,
            "category_l2": cat_l2,
            "region_path": new_region_path or "全国",
            "persona": new_persona,
            "depth_level": new_depth,
            "target_tool": new_target_tool,
            "key_issues": ["今回改定後の主要論点1", "主要論点2", "主要論点3"],
            "executive_summary": "改定版結論サマリー（3〜5行・定量数値と実務/投資アクションを含む）",
            "used_sources": {
                "notebooks": norm_notebooks if norm_notebooks else ["参照したNotebookLM正式名"],
                "doc_ids": ["参照したsnapshot_idまたは資料名"],
                "macro_ids": ["参照したSeries_ID"],
                "web_urls": ["一次情報URL（推測URL禁止・実測のみ）"],
            },
            "diff_from_prev": "上記4列差分比較表の核心変化を3行以内で要約",
            "final_prompt_text": "今回確定・実行した最終調査プロンプト全文",
            "next_review_date": "YYYY-MM-DD（次回定点見直し推奨日）",
            "tags": ["タグ1", "タグ2"],
        },
        ensure_ascii=False,
        indent=2,
    )

    prompt = f"""# AI向け：既存レポート資産の最新データ改定＆差分比較 統合指令書（Rev.{prev_rev} → Rev.{next_rev}）

## ① 改定条件（最新パラメータ）
- **対象シリーズ / 前回レポートID**：`{series_key or '(自動採番)'}` / `{prev_report_id}`（前回 Rev.{prev_rev} → 今回 **Rev.{next_rev}**）
- **レポート件名（ベース）**：{prev_title}
- **前回調査基準日 → 今回調査基準日**：`{prev_as_of}` → **`{bdate}`**
- **カテゴリー**：{cat_l1} ＞ {cat_l2}
- **対象地域**：{new_region_path or '全国'}
- **対象視点**：{PERSONA_OPTIONS.get(new_persona, new_persona)}
- **分析深度**：{DEPTH_OPTIONS.get(new_depth, new_depth)}
- **想定実行環境**：{TARGET_ENV_OPTIONS.get(new_target_tool, new_target_tool)}
- **追加・削除論点・今回の重点指示**：{str(revision_notes or '').strip() or '（特記なし。前回基準日以降の構造変化・前提崩壊の有無を最優先で検証すること）'}

## ② 継承する前回最終プロンプト骨格
以下の前回最終プロンプトの構成・分析軸を骨格として継承し、一般論のゼロからの書き直しを避けつつ、基準日 `{bdate}` 時点の最新データ・新着資料で全面アップデートすること：

{prompt_fence}markdown
{prev_prompt_body}
{prompt_fence}

## ③ 最新データ差し替えパック（3段階ティア付・前回以降の新着を明示）
- **参照対象NotebookLM**：{nb_line}{relay_note}
- **差し替え・追加参照資料（🆕＝前回基準日 `{prev_as_of}` 以降の新着）**：
{chr(10).join(doc_lines)}
- **差し替え・最新確認マクロ統計系列**：
{chr(10).join(macro_lines)}{tier3_block}
- **厳守ルール**：保有DB公表日までは内部DBを正本とし、`{prev_as_of}`〜`{bdate}` の空白期間のみ官公庁・中銀・IR等のWeb一次情報で補完すること。推測URLや未確認数値の創作は厳禁。

## ④ 前回レポートとの4列差分比較表 出力ルール（必須）
以下の前回レポート資産をベースラインとして参照し、レポート冒頭（エグゼクティブサマリー直後）に**必ず4列構成の差分比較表**を出力すること：

- **前回レポートURL**：{prev_doc_url or '（未登録）'}
- **前回結論要約（{prev_as_of}時点）**：
  {prev_summary or '（未登録）'}
- **前回主要論点**：
  {prev_issues or '（未登録）'}

### 必須出力テーブル形式（4列固定）
| 論点・指標 | 前回時点（{prev_as_of}） | 今回最新（{bdate}） | 変化の評価とアクション修正 |
| :--- | :--- | :--- | :--- |
| （主要論点・KPIごとに行を作成） | （前回数値・前提・結論） | （最新数値・新着事実） | （改善/悪化/前提崩壊の判定と具体的対応） |

## ⑤ 末尾資産メタJSONブロック出力ルール（改定版引き継ぎ・1ペースト登録対応）
最終レポートの出力末尾に、必ず以下のマーカー行に続けて **1つの ```json コードブロック** を出力すること（`series_key` / `parent_report_id` / `revision_no` / `source_history_id` は改版系譜維持のため下記実値をそのまま引き継ぐこと）：

{ASSET_BLOCK_MARKER}
```json
{revise_json_sample}
```
- `"diff_from_prev"` には上記4列差分比較表の核心変化を3行以内で要約すること。
- JSON内は厳密なダブルクォート・末尾カンマなしとし、改行は `\n` でエスケープすること。
"""
    prompt = prompt.strip()
    return {
        "prompt": prompt,
        "char_count": len(prompt),
        "est_tokens": estimate_tokens_ja(prompt),
        "preload_urls": tier3_urls,
        "notebook_count": len(norm_notebooks),
        "notebook_relay_active": nb_relay_active,
        "notebook_relay_phases": nb_phases,
        "output_kind": "ASSET_REVISE",
        "next_revision_no": next_rev,
    }
