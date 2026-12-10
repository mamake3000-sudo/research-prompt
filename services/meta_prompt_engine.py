"""AI向けメタ指令書（調査プロンプト生成指示）エンジン — 完全API消費ゼロ・決定論合成."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from config import (
    ACCESS_TIER_META,
    ALERT_DIRECTION_LABELS,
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

# 日本語句読点・括弧を巻き込まない厳密URL抽出正規表現（v1.0.1是正継承）
URL_EXTRACT_PATTERN = re.compile(
    r"https?://[^\s<>\"'`\u3000、。，．・！？「」『』（）【】［］〔〕〈〉《》]+"
)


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
    src_url = str(doc.get("source_url", "")).strip()
    note = _truncate(str(doc.get("key_metrics_note", "")), 90 if compact else 220)

    if compact:
        tail = f" | URL: {src_url}" if (tier == "WEB_URL_FALLBACK" and src_url) else (f" | NB: {nb}" if nb else "")
        return f"- {badge}[{db_id}] {title} ({pub}){tail}"

    parts = [f"- {badge}[{db_id}] **{title}**（公表: {pub}）"]
    if nb:
        parts.append(f"  - NotebookLM: `{nb}`")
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
    role_txt = str(tpl.get("role_instruction", "")).replace("{{base_date}}", bdate) or (
        f"あなたは私の専属リサーチ・ディレクターです。調査基準日（{bdate}）時点で、"
        "下記アプリ検知シグナル群と直近48時間のWeb世間トレンドを突合し、今調べるべき調査テーマを5案提案してください。"
    )
    scope_txt = str(tpl.get("research_scope_block", "")) or (
        "1) 下記アプリ検知の上位シグナル群を土台とする。\n"
        "2) Web検索で直近48時間の経済・国際・金融・拡張6領域のトップ話題を補完する。\n"
        "3) ①世間の最重要トレンド、②保有DB・統計異常から見える独自論点、③見落としがちな死角・逆張りリスクの3象限から計5案を選定する。"
    )
    out_fmt = str(tpl.get("output_sections_md", "")) or (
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

    role_txt = str(tpl.get("role_instruction", "")).replace("{{base_date}}", bdate) or (
        f"あなたは私の専属リサーチ・ディレクターです。調査基準日（{bdate}）のもと、"
        "以下の検知シグナルと保有DB3層スコープを最大限に活用し、最高精度の調査レポートを得るための"
        "『調査レポート用プロンプト』を設計してください。"
    )
    progress_txt = str(tpl.get("research_scope_block", "")) or (
        "いきなり最終プロンプトを確定せず、まず重点仮説（3〜5案）と3層スコープ内の優先資料選定を逆提案し、"
        "承認後に完成版調査プロンプトを出力してください。"
        if meta_mode == "META_DIALOGUE"
        else "対話ステップを省略し、参照ソース選定理由・完成版調査プロンプト・自己監査結果を1回で出力してください。"
    )
    sections_txt = str(tpl.get("output_sections_md", ""))
    fallback_url_rule = str(tpl.get("fallback_url_rule", "")) or (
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
    l1_lines = [_format_doc_line(d, compact=False if not compact else True) for d in layer1_docs] or ["- （自動該当なし：優先Notebookおよび下記統計をコア根拠とせよ）"]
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
